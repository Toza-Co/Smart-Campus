Task 1.7: Embedder warm-up readiness and resource limits

You are working on Smart Campus, a FastAPI backend with a React/Vite frontend. The backend runs the bge-m3 embedding model locally on CPU.

Problem

The Hugging Face cache volume exists, but GET /api/v1/health only runs SELECT 1. The backend can look healthy before the embedding model is loaded.

0. Branch setup
Track: DevOps. Base: origin/test. Working branch: devops/1.7-embedder-warmup.
Run git status and git fetch origin. Do not discard, stash or overwrite existing changes. If they block you, stop and report.
List the remote branches and identify the DevOps track branch. Check the repo docs for branch naming rules. If they require a different name, or the working branch exists with unrelated work, stop and report.
If the working branch already exists (it may contain only this prompt), use it. Otherwise run: git switch -c devops/1.7-embedder-warmup --no-track origin/test
The pull request targets the DevOps track branch. Compare it with origin/test. If the PR would include commits or changes unrelated to this task, stop and report before opening it. If you cannot identify the track branch, stop and ask. Do not guess.
On the working branch, save this prompt as docs/prompts/task-1.7-embedder-warmup.md (or in the repo's existing prompt folder) and commit it first. If you received it as pasted text, save it unchanged. If it is already a file elsewhere in the repo and untracked, move it there. That untracked file alone does not block you.
1. Inspect before editing

First read CLAUDE.md and the contributing docs, if they exist. Then read and report briefly:

The embedder: what warmup() does, whether it is synchronous, whether it runs a test embedding, how it reports failure, and whether two callers could load the model twice.
App startup and shutdown, the database pool, the health route and the shared error format.
Every user of /api/v1/health: Dockerfile, Compose, Kubernetes, CI, scripts, tests and frontend.
Worker count, container user, model library, Hugging Face cache path, volumes and Kubernetes manifests.

If the code contradicts an assumption below, or warmup() does not exist, stop and report.

2. Required behavior
Add GET /api/v1/health/live. It returns 200 while the process can serve requests. It does not check the database or the model.
Add GET /api/v1/health/ready. It returns 200 only when the embedder is ready and the database check succeeds. Otherwise it returns 503. Report warming_up, ready or failed for the embedder. Give the database check a short timeout.
Keep /api/v1/health working as before for compatibility, and report who still uses it.
Start warm-up at application startup, in the background, without blocking the event loop. The server must answer health requests while the model loads. Keep a reference to the background task and handle shutdown cleanly. Cancelling an asyncio task does not stop a thread that is already running.
If warm-up fails, log it and retry with increasing delays, capped at 60 seconds. Stay live but not ready. Make sure a failed load can really be retried.
Requests that need embeddings before the model is ready get 503. They must not start a second model load.
Follow the shared error format where it applies. Health responses must not expose exception details, secrets or connection strings.
Use one worker per pod. If the current setup uses more, report why before changing it.
3. Cache and Kubernetes
Confirm that the cache path used by the model library is on the persistent volume. Check the volume mount, the PersistentVolumeClaim, its access mode and write permission for the container user.
A new container must reuse the cache. An emptyDir is not enough.
Pin the model revision if the loader supports it and you can verify the revision. Do not invent one.
Point the liveness probe to /health/live and the readiness probe to /health/ready, using the full API paths. Make sure no startup or liveness probe restarts the container just because the model is still loading.
Update other health check users only where needed.
Set backend memory and CPU requests and limits. Initial test values: memory request 3Gi, limit 4Gi; CPU request 1, limit 2. These are not final. Change them based on measurements and available node capacity, and explain why.
Check that PyTorch thread settings suit the CPU limit.
4. Tests

Use a fake embedder that the test controls. Tests must not download the model. Cover:

Liveness is 200 and readiness is 503 while warm-up is blocked.
Readiness is 200 after warm-up succeeds with a working database.
A database failure makes readiness 503 and leaves liveness 200.
A failed warm-up is retried and can recover.
An early embedding request gets 503 and does not trigger another load.

Run the existing tests and lint checks too.

5. Real verification
Use an isolated test cache or volume. Do not delete existing volumes or cluster resources.
Cold start: record timestamps showing readiness going from 503 to 200 while liveness stays 200 once the server is listening.
Second start: replace the container and keep the volume. Compare cache files and size, and check the logs. Then start again with HF_HUB_OFFLINE=1 and confirm it becomes ready.
Measure time to ready, peak memory and CPU for: cold start, cached start, idle, and long and concurrent embedding requests. If ingestion runs in the backend container, measure a large batch too. Use synthetic text only.
State how each number was measured. Sampling tools such as docker stats can miss short peaks.
Validate the Kubernetes manifests. If a local cluster is available, check the probes and that a new pod reuses the cache. Do not deploy to a shared or remote cluster.
6. Documentation

Following the repo's documentation layout, record the endpoints, cache setup, test machine, commands, a measurement table, the final requests and limits, and the reason for them.

Never invent a measurement or a test result. If you cannot run a check, write "not verified", give the reason and the command to run, and leave that acceptance criterion open.

Acceptance criteria
[ ] Readiness fails during warm-up and passes afterward, checked locally.
[ ] A second container start does not re-download the model.
[ ] Resource numbers are documented with measurements.
Rules
Stay within this task. No LangChain, no unrelated refactoring, and no work on parking, computer vision or frontend CI.
Do not use or log student records. Do not commit secrets, model files or cache files.
Commit in small, clear commits, push only the working branch, and open a pull request into the DevOps track branch.
Do not merge, force-push, or push directly to test or the track branch.
Mark the pull request as a draft if any acceptance criterion is still open.
Final report

Give the PR link, files changed, decisions made, test results, each acceptance criterion with its evidence, and anything not verified.
