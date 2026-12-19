# Running the LLM with Kubernetes (Colab + tunnel)

The chat answers come from `qwen2.5:7b-instruct`, served by Ollama in the Colab
notebook [`backend/scripts/colab_llm_server.ipynb`](../backend/scripts/colab_llm_server.ipynb)
behind an ngrok tunnel. The backend calls it through its OpenAI-compatible API
(`app/llm/openai_compatible.py`). This page covers the cluster side.

## Where each setting lives

| Setting | Where | Committed value |
|---|---|---|
| `LLM_PROVIDER` | ConfigMap `smartcampus-config` | `fake` (offline, no endpoint, no key) |
| `LLM_BASE_URL` | ConfigMap | `https://colab-tunnel.invalid/v1` (placeholder) |
| `DEFAULT_LLM_MODEL` | ConfigMap | `qwen2.5:7b-instruct` |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `LLM_RETRY_BACKOFF_SECONDS`, `LLM_RETRY_MAX_BACKOFF_SECONDS`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS` | ConfigMap | `60`, `1`, `1.0`, `5`, `0.2`, `1024` |
| `LLM_API_KEY` | Secret `smartcampus-secrets` | placeholder only |

Real keys and tunnel URLs are never committed. `k8s/secret.yaml` holds
placeholders only.

Why these numbers: a full 1024-token answer takes about 35-40 s on a Colab
T4, so 60 s fits it with headroom. For a streamed answer the timeout applies
to each chunk, not the whole answer. Opening the connection has its own 10 s
limit, so a dead tunnel fails fast. One retry covers a brief tunnel 502 without
queueing extra work on the single GPU. Temperature 0.2 keeps answers close to
the cited text. 1024 tokens leaves room for Arabic, which uses about twice as
many tokens per word.

## Startup checks

The backend refuses to start (the container exits before uvicorn) when
`LLM_PROVIDER=openai_compatible` and:

- `ENVIRONMENT` is `staging` or `production` and `LLM_API_KEY` is empty, or
- `ENVIRONMENT` is `production` and `LLM_API_KEY` is a placeholder (contains
  `placeholder`, `your_`, `changeme` or `change_me`).

The error names the setting, never its value. `LLM_PROVIDER=fake` needs no
key anywhere.

## 1. Choose the shared key (once)

Generate a random key on your own machine and share it with the team over a
private channel, never in Git, an issue or a chat log:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Hex output can never contain one of the placeholder words above.

## 2. Create the real Secret outside Git (once per cluster)

Apply the manifests first (this creates the placeholder Secret), then replace
the Secret with the real values:

```bash
kubectl apply -f k8s/

kubectl create secret generic smartcampus-secrets \
  --from-literal=POSTGRES_PASSWORD='<db password>' \
  --from-literal=LLM_API_KEY='<shared key>' \
  --from-literal=OPENAI_API_KEY='' \
  --from-literal=HUGGINGFACE_API_KEY='' \
  --dry-run=client -o yaml | kubectl apply -f -
```

Type the values in your own terminal. Do not paste them into files in the
repository. Running `kubectl apply -f k8s/` (or `k8s/secret.yaml`) again later
puts the placeholders back; after that, repeat the command above.

Check that the key is set without printing it:

```bash
kubectl get secret smartcampus-secrets -o jsonpath='{.data.LLM_API_KEY}' | wc -c
```

A non-zero count means a value is stored.

## 3. Start Colab and set the key in Colab Secrets (each session)

1. Open the notebook in Colab and choose **Runtime -> Change runtime type -> T4 GPU**.
2. Open **Secrets** (key icon on the left sidebar). Add:
   - `SMARTCAMPUS_LLM_KEY` = the shared key from step 1,
   - `NGROK_AUTHTOKEN` = your ngrok token.

   Turn on **Notebook access** for both. Never type either value into a cell.
3. Run all cells in order.
   - Cell 4 starts a small proxy in front of Ollama. It answers `401` unless
     the request carries `Authorization: Bearer <shared key>`, and it checks
     itself before going on (no key -> 401, right key -> 200). It never prints
     the key. Ollama itself listens only on localhost.
   - Cell 5 prints the tunnel URL and the two `kubectl` commands for step 4.

## 4. Point the cluster at this session's tunnel URL (each session)

The free ngrok URL can change each time Colab starts. Patch the ConfigMap with
the URL printed by Cell 5, then restart the backend so it reads the new values:

```bash
kubectl patch configmap smartcampus-config --type merge \
  -p '{"data":{"LLM_PROVIDER":"openai_compatible","LLM_BASE_URL":"https://<tunnel>.ngrok-free.dev/v1"}}'

kubectl rollout restart deployment/backend-deployment
kubectl rollout status deployment/backend-deployment
```

Environment variables from a ConfigMap are read only when a pod starts, which
is why the restart is needed. `kubectl apply -f k8s/configmap.yaml` sets the
provider back to `fake`, so repeat the patch after it.

### Check that it worked

```bash
# 1. The ConfigMap holds the new URL
kubectl get configmap smartcampus-config -o jsonpath='{.data.LLM_BASE_URL}{"\n"}'

# 2. The new pod started with the Colab provider (the key shows only as llm_key_set)
kubectl logs deployment/backend-deployment -c backend | grep -m1 "LLM client ready"

# 3. The tunnel refuses requests without the key (expect 401)
curl -s -o /dev/null -w '%{http_code}\n' https://<tunnel>.ngrok-free.dev/v1/models

# 4. A chat question gets streamed tokens back
kubectl port-forward deployment/backend-deployment 8000:8000 &
curl -N -X POST http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message": "How many credit hours can I register in a regular term?"}'
```

Step 2 should show `provider=openai_compatible, model=qwen2.5:7b-instruct`.
In step 4, `event: token` lines mean the answer is coming from Colab. An
`event: error` line with `llm_auth_error` means the cluster key and the
Colab key differ. `llm_provider_error` or `llm_timeout` means the tunnel URL
is wrong or Colab is not running.

## 5. When Colab sleeps or disconnects

Colab stops idle sessions, and the tunnel URL then stops answering. What
happens:

- **Chat**: the question is still saved. The reply is one short SSE `error`
  event: *"The assistant is temporarily unavailable, please try again later."*
  The `code` field says why (`llm_provider_error`, `llm_timeout`,
  `llm_auth_error`). The message never contains the URL, the key or exception
  text, and the web app shows it in place of the answer.
- **Everything else** keeps working: transcripts, dashboard, eligible courses,
  auth and the health endpoints.
- **Pods stay ready.** `/api/v1/health/live` and `/api/v1/health/ready` never
  call the LLM, so Kubernetes does not restart or remove pods when Colab is off.
- **Logs** show `chat turn failed, LLM unavailable ... code=...` with ids and
  the error code only.

A stopped tunnel usually answers at once, so the message comes quickly. If
Colab is up but Ollama hangs, the user waits at most about two minutes (two
60 s attempts plus the backoff) before the message.

To recover, restart the notebook (step 3) and, if the URL changed, repeat
step 4. To switch the LLM off deliberately, patch `LLM_PROVIDER` back to
`fake` and restart the deployment.

With `ROUTER_MODE=llm` (not the default), the intent router also calls the
LLM. If Colab is down it falls back after `ROUTER_TIMEOUT_SECONDS` and asks the
user to clarify, rather than showing the unavailable message.
