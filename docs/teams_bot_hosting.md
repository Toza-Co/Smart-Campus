# Teams bot: hosting and service hours

Decision record for task 1.10 (#181). The bot itself is built in task 7.16;
this page records where each part runs, when it is available, and how to
start, stop and check it during the test phase.

## Decision summary

| Topic | Decision |
|---|---|
| Backend (FastAPI, Postgres, embedder) | Runs on a team laptop with Docker Compose. |
| LLM | `qwen2.5:7b-instruct` on Google Colab, behind its own tunnel ([docs/llm_kubernetes.md](llm_kubernetes.md)). |
| Service hours (test phase) | Only while the team is testing, in a private Teams channel, before any deployment. Outside those sessions the bot is off. |
| Production hours | To be decided with the doctor and IT. |
| Production hosting | To be decided with the doctor and IT. |
| Component owners | Not assigned yet (see [Owners](#owners)). |

## Architecture

```
Teams (private channel)
   |
   v
Azure Bot  (registration only: holds the messaging endpoint and app credentials)
   |
   v  HTTPS
Tunnel 1: laptop tunnel  https://<laptop-tunnel-host>/<teams-route>
   |       exposes ONLY the Teams route
   v
FastAPI Teams route (task 7.16) on the laptop
   |
   v
Existing chat service (router -> retrieval -> prompt -> LLM client)
   |
   v  HTTPS + Authorization: Bearer <shared key>
Tunnel 2: Colab tunnel   https://<colab-tunnel-host>/v1
   |
   v
Key-checking proxy -> Ollama (qwen2.5:7b-instruct) on the Colab GPU
```

There are **two separate tunnels**:

1. **Colab tunnel**, created by the Colab notebook each session. The backend
   uses it to reach the LLM. Its URL goes into the laptop's `.env` as
   `LLM_BASE_URL`.
2. **Laptop tunnel**, started on the laptop so Teams (through Azure Bot) can
   reach the bot route. Its URL is the Azure Bot messaging endpoint.

The laptop tunnel must expose **only the Teams route**. Transcripts,
dashboard, chat, auth, uploads, `/docs` and every other route hold or reveal
student data and must not be reachable through it. Do not tunnel the whole
port without a path rule.

`<teams-route>` is the path task 7.16 defines. It is a placeholder here.

## Protecting the LLM endpoint

The Colab endpoint needs the shared key set up in task 1.8. The notebook
rejects any request without `Authorization: Bearer <shared key>`, and the
backend sends it from `LLM_API_KEY`. The key lives in Colab Secrets and in the
laptop's local `.env` only. It is never committed. Setup and rotation are in
[docs/llm_kubernetes.md](llm_kubernetes.md).

## Start, stop and check

Replace every `<...>` with your own value at run time. Never commit them.

### 1. Start Colab (LLM)

Follow [docs/llm_kubernetes.md, step 3](llm_kubernetes.md#3-start-colab-and-set-the-key-in-colab-secrets-each-session):
open `backend/scripts/colab_llm_server.ipynb` on a T4 runtime, make sure
`SMARTCAMPUS_LLM_KEY` and `NGROK_AUTHTOKEN` are in Colab Secrets, and run all
cells. Cell 5 prints the Colab tunnel URL.

### 2. Start the stack on the laptop

In the repository root, set these in your local `.env` (not in Git):

```
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://<colab-tunnel-host>/v1
LLM_API_KEY=<shared key>
DEFAULT_LLM_MODEL=qwen2.5:7b-instruct
```

Then start (or restart) the stack:

```bash
docker compose up --build -d
# After changing .env while it is running:
docker compose up -d --force-recreate backend
docker compose ps
```

### 3. Start the laptop tunnel (Teams route only)

Any HTTPS tunnel works if it can restrict paths. Example with an ngrok
traffic policy that refuses every path except the Teams route. Save it
outside the repository, for example as `~/teams-only.yml`:

```yaml
on_http_request:
  - expressions:
      - "req.url.path != '/<teams-route>'"
    actions:
      - type: deny
        config:
          status_code: 404
```

```bash
ngrok http 8000 --traffic-policy-file ~/teams-only.yml
```

Set the Azure Bot messaging endpoint to `https://<laptop-tunnel-host>/<teams-route>`.
If the tunnel URL changes between sessions, update the endpoint each time
(a fixed tunnel domain avoids this).

This example is not verified: check the policy syntax against your ngrok
version. The Colab notebook also uses ngrok, so also check how many tunnels
your ngrok account may run at once; a second account or another tunnel tool
for the laptop may be needed.

Check that the tunnel blocks everything else (expect `404`):

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<laptop-tunnel-host>/api/v1/health
curl -s -o /dev/null -w '%{http_code}\n' https://<laptop-tunnel-host>/docs
```

### 4. Check

On the laptop:

```bash
# Backend and database (also used by the Compose health check)
curl -s http://localhost:8000/api/v1/health

# LLM reachable and key accepted
curl -s http://localhost:8000/api/v1/health/llm
```

`/api/v1/health/llm` returns only a status word:

| `status` | HTTP | Meaning | What to do |
|---|---|---|---|
| `ok` | 200 | Colab answers, accepts the key and lists the model. | Nothing. |
| `fake` | 200 | `LLM_PROVIDER=fake`: offline test answers, no Colab. | Set the provider in `.env` if you meant to use Colab. |
| `unauthorized` | 503 | Colab rejects the key. | Make `LLM_API_KEY` in `.env` match `SMARTCAMPUS_LLM_KEY` in Colab Secrets. |
| `down` | 503 | Tunnel off, wrong URL, Ollama stopped, model missing or no answer within 3 s. | Check Colab is running and `LLM_BASE_URL` matches this session's URL. |

The result is cached for 10 seconds, so a fix can take up to 10 s to show.
The check is a `GET /models` request: it does not run the model, so it does
not slow down answers.

`/api/v1/health/llm` is not a liveness or readiness check and never will be.
`/api/v1/health/live`, `/api/v1/health/ready` and `/api/v1/health` stay 200
when Colab is off.

### 5. Stop everything

```bash
# Laptop tunnel: Ctrl+C in its terminal (Teams can no longer reach the bot)
docker compose stop          # or: docker compose down  (keeps the data volume)
```

In Colab: **Runtime -> Disconnect and delete runtime**. This ends the Colab
tunnel; the next session gets a new URL unless a fixed domain is used.

Do not use `docker compose down -v` unless you mean to delete the database
volume.

## Fallback behavior

The bot (task 7.16) should not leave students waiting when the LLM is off.
Expected behavior:

- Before answering (or when an answer fails), it reads `/api/v1/health/llm`.
- If the status is not `ok`, it replies with the same short message as the web
  chat: *"The assistant is temporarily unavailable, please try again later."*
  It never shows the status word, URL, key or error text to the user.
- `unauthorized` is a setup mistake: same message to the user, and the team
  fixes the key.
- `fake` only appears on a test setup; the bot may answer with the fake
  model's text there.
- Because of the 10 s cache, the bot may report an outage or recovery up to
  10 s late.

Inside the chat service the same happens on its own: if the LLM fails during
an answer, the stream ends with that message (task 1.8).

## Owners

| Component | Owner |
|---|---|
| Laptop backend (Compose stack, `.env`) | TBD |
| Colab LLM session and shared key | TBD |
| Laptop tunnel | TBD |
| Azure Bot registration | TBD |
| Teams private channel and app upload | TBD |

## Azure

| Item | Result |
|---|---|
| Azure for Students works with the Nile email | TBD |
| Azure Bot tier used | TBD (Free expected) |

## LLM speed

Not applicable: LLM runs on Colab. Speed depends on the GPU Colab assigns each session.

## Open questions for the doctor and IT

1. Can we upload a custom Teams app (sideloading) in the university tenant,
   for the private test channel and later for students?
2. Where should the backend and the LLM run in production (university server,
   cloud subscription, other), and who maintains them?
3. What service hours are expected in production (for example office hours,
   registration periods, always on)?
