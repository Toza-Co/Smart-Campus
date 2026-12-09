# Security notes: demo student-ID login (Task 7.15)

## What demo mode is

Demo mode is **identification, not authentication**. There are no passwords,
tokens or sessions.

1. The student types a 9-digit ID from the anonymized spreadsheet.
2. `POST /api/v1/auth/demo-login` with `{"student_id": "<9 digits>"}` checks
   that the ID exists in `students` and returns
   `{"demo_mode": true, "curriculum": ..., "department": ...}`. It does not
   echo the ID.
3. The frontend then sends the ID in the `X-Student-Id` header on every
   student-scoped request (`/students/me/...`, `/transcripts/...`).
   `get_current_student_id()` in `backend/app/api/deps/identity.py` is the
   only place that header is read.

Malformed and unknown IDs get the same response, so the endpoint does not say
which one it was:

```json
401 {"error": {"code": "unauthenticated", "message": "Unknown or invalid student ID."}}
```

When `AUTH_MODE` is not `dev`, the login route returns
`404 {"error": {"code": "feature_disabled", ...}}` without touching the
database, and every student-scoped route returns `401`.

## Threat model

- **Anyone who can reach the backend can read any student in the sheet.** The
  `X-Student-Id` header is trusted as-is; knowing (or guessing) a 9-digit ID is
  enough to read that student's dashboard, eligible courses and transcript
  uploads. The login route also confirms whether an ID exists.
- There is no rate limiting, lockout or allowlist (out of scope for 7.15), so
  IDs can be enumerated.
- This is acceptable **only for anonymized test data**. Never load real student
  records into a database that runs with `AUTH_MODE=dev`.

## Rules

- **Never expose a backend running `AUTH_MODE=dev` on a public URL** (no ngrok,
  public tunnel, port-forward to the internet, or shared hosting). Keep it on
  `localhost` or a private network.
- `AUTH_MODE` defaults to `none` in settings, `.env.example`, Docker Compose
  (`${AUTH_MODE:-none}`) and the Kubernetes ConfigMap.
- The settings validator refuses to start with `AUTH_MODE=dev` when
  `ENVIRONMENT` is `staging` or `production`.
- Logs never contain a full student ID: new log lines use `mask_student_id()`,
  which keeps only the last 3 characters (`******101`). The error handlers do
  not log request bodies or headers.

## Enabling it locally

```bash
# .env (local development only)
ENVIRONMENT=development
AUTH_MODE=dev
```

Restart the backend, then:

```bash
curl -s -X POST http://localhost:8000/api/v1/auth/demo-login \
  -H 'Content-Type: application/json' -d '{"student_id": "<9-digit demo id>"}'
curl -s http://localhost:8000/api/v1/students/me/dashboard -H 'X-Student-Id: <same id>'
```

Use IDs from the demo seed (`docs/demo_data.md`) or the anonymized sheet only.
`X-Student-Id` is in the CORS allowed headers, so the browser frontend can send
it.

## How Task 7.9 replaces it

Task 7.9 (university login) replaces the body of `get_current_student_id()`
with verified authentication (token or session) and keeps its contract: it
returns the 9-digit text student ID or raises `401 unauthenticated`. Routes do
not change, because they all depend on that one function. At the same time,
the demo login route (`backend/app/api/v1/auth.py`), the `X-Student-Id` header
handling and the `dev` value of `AUTH_MODE` can be removed.
