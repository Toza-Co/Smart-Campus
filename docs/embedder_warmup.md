# Embedder warm-up, health probes and backend resources (Task 1.7)

The backend runs `BAAI/bge-m3` on CPU. It loads the model in the background
after startup, so the server answers HTTP while the model downloads or loads.
Probes tell Kubernetes apart "process is alive" from "ready for traffic".

## Endpoints

| Endpoint | 200 when | Otherwise | Used by |
|---|---|---|---|
| `GET /api/v1/health/live` | the event loop answers HTTP | (no response: process is stuck or dead) | Kubernetes `startupProbe`, `livenessProbe` |
| `GET /api/v1/health/ready` | embedder is `ready` **and** `SELECT 1` succeeds within 2 s (pool acquire + query) | `503` | Kubernetes `readinessProbe` |
| `GET /api/v1/health` (legacy) | `SELECT 1` succeeds (5 s timeout) | `503` in the shared error envelope | Dockerfile `HEALTHCHECK`, Compose `healthcheck`, README |

Liveness never checks the database or the model, so a slow download or load
never restarts the container.

Readiness body (same shape for 200 and 503, `Cache-Control: no-store`):

```json
{"status": "not_ready", "service": "smart-campus-api",
 "checks": {"embedder": "warming_up", "database": "ok"}}
```

* `checks.embedder`: `warming_up` (loading, or not started yet), `ready`, or
  `failed` (last attempt failed; a retry is scheduled).
* `checks.database`: `ok` or `unavailable`.
* No exception text, host names or connection strings are returned. Failures
  are logged server-side (the readiness DB check logs only the exception type).

The readiness response is a status report, not an error, so it does not use the
`{"error": ...}` envelope. Requests that need embeddings do use it (see below).

The legacy `/api/v1/health` is unchanged. It still gates the frontend in
Compose (`depends_on: service_healthy`), so the frontend starts as soon as the
database is up rather than waiting up to ~20 minutes for a first model download.

## Warm-up behaviour

Code: `app/services/embedding_client.py` (`LocalQueryEmbedder`,
`warmup_with_retry`), `app/main.py` (lifespan).

* At startup the lifespan creates the DB pool and the LLM client, then starts
  `warmup_with_retry(get_embedder())` as an `asyncio` task and stores it on
  `app.state.embedder_warmup_task`. Startup does not wait for it.
* The load (`BgeM3Embedder()` + one probe embedding of a fixed synthetic
  string, validated for dimension and finite values) runs on a **daemon
  thread**, not on the event loop and not in the default executor.
* Single flight: concurrent `warmup()` callers share one load (`_load_lock`).
* `embed_query()` never loads the model. Before warm-up succeeds it raises
  `EmbedderNotReadyError` -> `503 {"error": {"code": "embedder_not_ready", ...}}`.
  `POST /api/v1/chat` checks this in its `get_context_retriever` dependency, so
  a too-early chat gets a JSON 503 before anything is persisted or streamed.
* Re-ranker (off by default): when `RERANKER_ENABLED=true` the lifespan warms
  it up with the same retry loop, `/health/ready` adds `checks.reranker` and
  waits for it, and an early chat gets 503 `reranker_not_ready`. Disabled, it
  is not started, not loaded and not part of readiness. See
  `docs/reranker_evaluation.md`.
* Failure: the error is logged with its traceback, status becomes `failed`,
  and the load is retried after 1, 2, 4, 8, 16, 32, 60, 60, ... seconds. A
  failed load leaves no partial state (`_embedder` stays `None`), so the retry
  is a real fresh attempt. The pod stays live but not ready.
* Shutdown: the task is cancelled and awaited, then the embedder is closed.
  Cancelling cannot stop a thread that is already loading. Because it is a
  daemon thread outside the default executor, shutdown does not wait for it,
  and its late result is discarded.
* One uvicorn worker per pod (`--workers 1` in the Dockerfile `CMD` and the
  Deployment). Compose dev uses `--reload`, which also runs one app process.
  More workers would each load their own ~2 GB copy of the model.

### Model revision and safetensors conversion

* `EMBEDDING_MODEL_REVISION` (default `5617a9f61b028005a4858fdac845db406aefb181`)
  is passed to `SentenceTransformer(revision=...)`. That is the `main` commit of
  `BAAI/bge-m3` on the Hub (last modified 2024-07-03), checked via
  `https://huggingface.co/api/models/BAAI/bge-m3/revision/main` on 2026-11-30.
  The downloaded cache has the snapshot directory of that same commit. Change it
  together with `EMBEDDING_MODEL`. Set it empty to follow `main`.
* bge-m3 ships only `pytorch_model.bin`. After loading a `.bin` file,
  transformers starts a background thread that downloads `model.safetensors`
  from a community conversion PR (`refs/pr/130` here), outside the pinned
  revision. We observed this during the first cold start: about 2.2 GB of extra
  download and cache, plus CPU contention that slowed the model load from ~11 s
  to ~4 min. `BgeM3Embedder` now sets `DISABLE_SAFETENSORS_CONVERSION=1`
  before loading. An existing cache may still hold
  `hub/models--BAAI--bge-m3/blobs/*.incomplete` and a second snapshot
  directory from that thread. They are not used and can be deleted.

### PyTorch threads

torch sizes its thread pool from the node's core count (16 on the test
machine), not from the container CPU limit. The Deployment sets
`OMP_NUM_THREADS=2` and `MKL_NUM_THREADS=2` to match `limits.cpu: 2`, and
`TOKENIZERS_PARALLELISM=false`. Measured under `--cpus 2` (table below), the
default 16 threads made a long query 28x slower (p50 40 s vs 1.4 s), because
the container was throttled in 3684 of 3688 CFS periods. Keep the two values
in step if the CPU limit changes.

## Cache and Kubernetes

* `HF_HOME=/home/appuser/.cache/huggingface` (Dockerfile, Compose, Deployment).
  The library cache is `$HF_HOME/hub`, and the Xet logs go to `$HF_HOME/xet`.
  Both are on the volume.
* Compose: named volume `hf_cache` (`smartcampus_hf_cache`). On first use
  Docker copies the image directory's ownership (`appuser`, uid 1001), so it is
  writable.
* Kubernetes: `hf-cache-pvc` (`ReadWriteOnce`, 5Gi) is mounted at `HF_HOME`.
  It is a PVC, not an `emptyDir`, so a replaced pod reuses the cache. A fresh
  PV is usually root-owned, so the pod now sets `runAsUser/runAsGroup/fsGroup:
  1001` with `fsGroupChangePolicy: OnRootMismatch` (no recursive chown of the
  ~2.2 GB cache on every start).
* Cache size: about 2.2 GB for bge-m3 (`pytorch_model.bin` 2.27 GB, tokenizer
  files about 22 MB). 5Gi leaves room.
* **Open risk:** the Deployment has `replicas: 2` with a `ReadWriteOnce` PVC.
  That works only when both pods land on the same node. On a multi-node cluster
  the second pod fails to attach the volume. Before running on more than one
  node, use a `ReadWriteMany` storage class or `replicas: 1`. This change does
  not alter the replica count.

Probes (`k8s/backend.yaml`):

| Probe | Path | Settings | Why |
|---|---|---|---|
| startup | `/api/v1/health/live` | period 5 s, timeout 3 s, failureThreshold 24 (2 min) | only waits for uvicorn to listen (measured 2.8–3.7 s) |
| liveness | `/api/v1/health/live` | period 10 s, timeout 5 s, failureThreshold 3 | restarts only a hung process, never a loading model |
| readiness | `/api/v1/health/ready` | period 5 s, timeout 3 s, failureThreshold 3 | no traffic until model + DB are ready; DB check capped at 2 s |

## Final requests and limits

| | request | limit |
|---|---|---|
| CPU | `1` | `2` |
| Memory | `2560Mi` | `4Gi` |

Why (numbers from the table below):

* **Memory request 2560Mi** (initial test value was 3Gi): process peak RSS was
  2.0–2.1 GiB at every stage of serving (cold or cached load, idle, long and
  concurrent queries). 2560Mi leaves about 20% headroom.
* **Memory limit 4Gi**: with the fix, the highest cgroup figure was 3.0 GiB,
  during the cold download (3.8 GiB before the fix, when the extra safetensors
  download was also running). Most of it is page cache from writing the
  2.1 GiB file and is reclaimable. The limit was never reached
  (`memory.events max 0`, `oom 0`).
  4Gi keeps that from causing reclaim pressure, and also covers a
  batch-sized embed (2.5 GiB peak RSS) if anyone runs one inside the pod.
* **CPU request 1**: idle is 0.06 cores and loading averages about 0.8 cores.
  One core guarantees a query still completes in a few seconds on a busy node.
* **CPU limit 2**: encoding saturates the limit (1.9–2.0 cores). Queries are
  serialized behind one encode lock, so throughput is about one long query per
  1.4–1.7 s regardless of concurrency. A higher limit only helps if
  `OMP_NUM_THREADS` is raised with it.
* Node capacity was not measured (no cluster available). Two replicas need
  2 CPU and 5Gi of allocatable memory requested, and up to 4 CPU / 8Gi at the
  limits.

## Measurements

### Test machine

* Windows 11 Home, Docker Desktop (engine 29.9.2, WSL2 kernel 6.6.87.2).
* Intel Core Ultra 9 285H, 16 logical CPUs visible to Docker, 15.3 GiB RAM for
  the Docker VM.
* Image `smartcampus-backend:latest` (built 2026-11-26 from the same
  `backend/Dockerfile` and `requirements.txt`, which this task does not change):
  Python 3.11.18, torch 2.15.0+cpu, sentence-transformers 6.3.0, transformers
  5.24.1, huggingface_hub 2.4.0. The branch code was bind-mounted at `/app`.
* Every container ran with `--cpus 2 --memory 4g --memory-swap 4g`,
  `OMP_NUM_THREADS=2`, `MKL_NUM_THREADS=2`, `TOKENIZERS_PARALLELISM=false`,
  `uvicorn --workers 1`, `LLM_PROVIDER=fake`, `ROUTER_MODE=passthrough`. It was
  attached to a throwaway `pgvector/pgvector:pg16` container on its own network.
* Isolated cache volumes `sc17_hf_cache` and `sc17_hf_cache2`, created empty for
  this test. Existing volumes were not used or deleted.
* Internet download rate to the Hub during the cold runs was about 1.3–1.8 MB/s.
  The cold time to ready is dominated by it (about 21 min here). On a faster
  link expect roughly download time + 15 s.

### How each number was measured

* **Time to listening / ready:** a host script polled `/health/live` and
  `/health/ready` every 0.25 s from `docker run` (t = 0) and logged every state
  change with a timestamp.
* **cgroup memory peak:** `/sys/fs/cgroup/memory.peak` inside the container.
  This is an exact kernel high-water mark since container start, not a sample.
  It counts page cache. On a cached start, the model's file pages are often
  still charged to the previous container's cgroup, so this number is too low
  there. The test was not allowed to drop the VM page cache to avoid that.
* **Process peak RSS:** `VmHWM` from `/proc/1/status`, the uvicorn process's
  exact high-water mark. It does not depend on cgroup charging, so this is the
  number used for sizing.
* **CPU:** `usage_usec` from `cpu.stat`, sampled every 0.2 s inside the
  container. "avg" is over the whole phase, and "peak" is the highest 1 s
  window. Throttling comes from `nr_throttled` / `throttled_usec` deltas.
* **Network:** `/sys/class/net/eth0/statistics/rx_bytes` of the container.
* **Request load:** `POST /api/v1/chat` with synthetic English/Arabic word
  salad (no real records). The `campus_knowledge` table is empty, so each
  request embeds the query (the first 2000 chars,
  `RETRIEVAL_MAX_QUERY_CHARS`), runs the vector search and returns the
  fallback answer without calling an LLM. Latency was measured on the client
  to the end of the SSE stream.
* `docker stats` was not used.

### Results

| Phase | Time to listening | Time to ready | Process peak RSS (VmHWM) | cgroup memory.peak | CPU avg / peak 1 s (cores) | Other |
|---|---|---|---|---|---|---|
| Cold #1, empty volume (before the conversion fix) | 3.4 s | 1185.7 s | 2125 MiB | 3868 MiB (2.9 GiB of it inactive page cache) | 0.11 / 1.08 | 2094 MiB received. Model load took ~4 min because of the PR download (see above) |
| Cold #2, empty volume (with the fix) | 3.3 s | 1276.9 s | 2061 MiB | 3086 MiB (2.1 GiB of it inactive page cache) | 0.10 / 1.10 | 1665 MiB received (Xet-compressed). Weights finished at +1251 s and the tokenizer at +1271 s, so the load itself took about 5 s. One snapshot (the pinned commit), no `.incomplete` files, no discussions/PR requests, cache 2.1 GB |
| Cached start, online, new container, same volume | 3.7 s | 15.0 s (load 11.4 s) | 2012 MiB | 798 MiB (undercounted) | 0.77 / 1.10 | 0.1 MiB received; 5 metadata HTTP calls; cache files identical |
| Cached start, `HF_HUB_OFFLINE=1` | 2.8 s | 10.1 s | 2011 MiB | 798 MiB (undercounted) | 0.82 / 1.16 | 0 bytes received; 0 outbound HTTP calls |
| Idle, 60 s after ready | | | | 740 MiB current | 0.06 / 0.11 | |
| Long: 10 sequential chats at the 4000-char cap | | | | | 1.89 / 2.01 | all 200; p50 1.67 s, max 1.95 s |
| Concurrent: 64 chats, 16 in parallel, 2000 chars | | | 2062 MiB (after both load phases) | | 1.99 / 2.02 | all 200; 86 s wall, 0.74 req/s, p50 21.4 s, p95 21.7 s |
| Threads check, `OMP_NUM_THREADS=2` (offline start) | | 10.1 s | | | 1.79 / 2.01 | 10 long chats p50 1.41 s, max 1.63 s; throttled 78/147 periods, 0.3 s |
| Threads check, torch default (16 threads) | | 25.8 s | | | 1.74 / 2.65 | 10 long chats p50 40.0 s, max 93.2 s; throttled 3684/3688 periods |
| Ingestion-style batch (separate container, not the serving pod) | | load 6.8 s | 2550 MiB | | | 128 texts of 2000 chars, batch 16: 200.7 s, 1.57 s/text |

No container had an OOM kill (`memory.events`: `oom 0`, `oom_kill 0`).

Second start, cache comparison: the volume was listed before and after the
cached start (`find -type f` with size and mtime) and the two lists were
identical. `pytorch_model.bin` (2,271,145,830 bytes) was not rewritten. The
online cached start made 5 small Hub metadata requests (HEAD/GET of the pinned
revision's file list) and no file downloads.

### Commands

```bash
# isolated database + cache (throwaway)
docker network create sc17-net
docker run -d --name sc17-pg --network sc17-net -e POSTGRES_USER=test_admin \
  -e POSTGRES_PASSWORD=test_secret_2026 -e POSTGRES_DB=smartcampus_test_db pgvector/pgvector:pg16
docker run --rm --network sc17-net -e DATABASE_URL=postgresql+asyncpg://test_admin:test_secret_2026@sc17-pg:5432/smartcampus_test_db \
  -e POSTGRES_USER=test_admin -e POSTGRES_PASSWORD=test_secret_2026 -e POSTGRES_SERVER=sc17-pg \
  -e POSTGRES_DB=smartcampus_test_db smartcampus-backend:latest python -m app.db.migrate
docker volume create sc17_hf_cache

# backend under the pod's limits (add -e HF_HUB_OFFLINE=1 for the offline run)
docker run -d --name sc17-backend --network sc17-net -p 18000:8000 \
  --cpus 2 --memory 4g --memory-swap 4g \
  -v "$PWD/backend:/app" -v sc17_hf_cache:/home/appuser/.cache/huggingface \
  -e DATABASE_URL=postgresql+asyncpg://test_admin:test_secret_2026@sc17-pg:5432/smartcampus_test_db \
  -e POSTGRES_USER=test_admin -e POSTGRES_PASSWORD=test_secret_2026 -e POSTGRES_SERVER=sc17-pg \
  -e POSTGRES_DB=smartcampus_test_db -e LLM_PROVIDER=fake -e ROUTER_MODE=passthrough \
  -e OMP_NUM_THREADS=2 -e MKL_NUM_THREADS=2 -e TOKENIZERS_PARALLELISM=false \
  smartcampus-backend:latest uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1

# watch the probes
while :; do date +%T.%N; curl -s -o /dev/null -w "live=%{http_code} " localhost:18000/api/v1/health/live; \
  curl -s localhost:18000/api/v1/health/ready; echo; sleep 0.25; done

# exact peaks inside the container
docker exec sc17-backend sh -c 'cat /sys/fs/cgroup/memory.peak; grep VmHWM /proc/1/status; \
  cat /sys/fs/cgroup/cpu.stat /sys/class/net/eth0/statistics/rx_bytes'

# compare cache contents between starts
docker run --rm -v sc17_hf_cache:/c alpine sh -c 'cd /c && du -sk . && find . -type f -exec stat -c "%s %Y %n" {} \; | sort -k3'

# manifest validation
docker run --rm -v "$PWD/k8s:/k8s:ro" ghcr.io/yannh/kubeconform:latest -strict -summary /k8s
```

## Not verified

* **Kubernetes probes and cache reuse on a real cluster:** not verified. No
  local cluster was available (no kubectl context; Docker Desktop Kubernetes is
  off). The manifests pass strict `kubeconform` schema validation. To check on
  a local cluster (kind / minikube / Docker Desktop):

  ```bash
  kubectl apply -f k8s/
  kubectl get pods -w                       # backend Running, READY 0/1 until bge-m3 loads
  kubectl describe pod -l app.kubernetes.io/name=backend | grep -A3 -E "Liveness|Readiness|Startup"
  kubectl exec deploy/backend-deployment -- ls -la /home/appuser/.cache/huggingface/hub
  kubectl delete pod -l app.kubernetes.io/name=backend   # new pod should be ready in ~15 s, no download
  ```

* **Node capacity:** unknown, because there is no target cluster to inspect.
  Check `kubectl describe node` allocatable against the requests above before
  deploying two replicas.
* **Fresh-node memory on a cached start:** the cgroup figure for cached starts
  is too low (see "How each number was measured"). Sizing uses process RSS
  instead. Cold run #2, where the model pages were charged to that container,
  showed 3.0 GiB including about 2.1 GiB of reclaimable page cache. A cached
  start on a node with a cold page cache was not measured directly.
