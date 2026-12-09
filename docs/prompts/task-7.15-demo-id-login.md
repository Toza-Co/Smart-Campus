# Task 7.15: Temporary student-ID login (demo mode)

Smart Campus backend (FastAPI, PostgreSQL). GitHub issue #165. Track: Back-end. Depends on 2.13 (closed). Replaced later by 7.9 (university login).

## Goal
This is identification only, not authentication. No passwords, tokens or sessions. The student types an ID from the anonymized spreadsheet, the backend checks that it exists, and the frontend then sends it in the `X-Student-Id` header. The existing `get_current_student_id` dependency stays the single place where identity is resolved, so 7.9 can replace it later. We do not deploy to production; this is for development and testing. If issue #165 differs from this prompt, this prompt wins. Tell me about any difference.

## Assumptions to verify in the code (do not trust them)
- `backend/app/api/deps/identity.py` has `get_current_student_id` and `normalize_student_id` (`^[0-9]{9}$`). The dashboard, eligible-courses and transcript routes already use it.
- `AUTH_MODE` has two values, `none` (default) and `dev`. `dev` accepts the `X-Student-Id` header, and a settings validator rejects `dev` when `ENVIRONMENT` is staging or production (tested in `backend/app/tests/api/test_dashboard_and_eligible.py`).
- `students.student_id` is a `bigint`, and the repository converts with `int(student_id)`. IDs are always 9 digits, so this is unambiguous. The API must keep the 9-digit text.
- The upload route returns 404 `feature_disabled` when switched off.
- `CORS_ALLOWED_HEADERS` in `backend/app/main.py` does not include `X-Student-Id`.
If anything contradicts these, stop and report before continuing.

## Rules
- Run `git status` and `git fetch origin` first. Do not discard or stash existing changes. Read `CLAUDE.md` and the contributing docs if they exist.
- Branch hierarchy: `test` -> task branch. Identify the Back-end track branch from the remote branches. Create `feature/demo-id-login` from the updated track branch. If the track branch is behind or has diverged from `test`, report it and ask. Do not merge or rebase shared branches.
- Save this prompt unchanged as `docs/prompts/task-7.15-demo-id-login.md` (or the repo's prompt folder) and commit it first.
- Open a pull request into the Back-end track branch with `Refs #165` in the description. Do not merge, force-push, or push to `test` or a track branch.
- Smallest change that does the job. Do not weaken or edit existing tests to make them pass, except to add cases.
- Never invent a result. Write "not verified" with the reason.
- No student data in Git or in logs. Do not commit `.env`, secrets or the spreadsheet.

## Out of scope
JWT, tokens, passwords, sessions, rate limiting, an ID allowlist, linking chat sessions to students, frontend changes, the dashboard payload (7.3), and changing the default of `AUTH_MODE` (it stays `none`).

## Tasks

### 1. Login route
- `POST /api/v1/auth/demo-login` with body `{ "student_id": "<text>" }`. Declare `student_id` as a plain `str` in the schema, so the format check happens in code and produces the same 401 as an unknown ID. A missing field returns the normal validation error.
- Reuse `normalize_student_id`, then check that the student exists in `students` through a repository method (same pool and connection style as the other repositories). Convert to int only inside the repository.
- Success: `200 { "demo_mode": true, "curriculum": ..., "department": ... }`. Do not echo the student ID.
- Malformed and unknown IDs must return the **same** 401: same status, error code, message and JSON shape. The existing dependency's message for a bad format is different, so use one generic message for the login route and do not include the ID in it.
- Only when `AUTH_MODE == "dev"`. Otherwise return 404 `feature_disabled`, copying the pattern used by the transcript upload route.
- Register the router following the existing structure and error envelope.

### 2. CORS
Add `X-Student-Id` to `CORS_ALLOWED_HEADERS`. Check that `docker-compose.yml` (and any k8s config) passes `AUTH_MODE` to the backend. If it does not, add a passthrough that defaults to `none`, and report it. Do not enable `dev` anywhere by default.

### 3. Logging
New code must not log a full student ID. Add a small helper that masks all but the last 3 digits and use it in any new log line. Check that the error handler does not log the ID for the new route.

### 4. Existing guard
Keep the validator that rejects `AUTH_MODE=dev` in staging and production unchanged. Confirm its existing test still passes.

### 5. Docs
- New `docs/security.md`: the demo-mode threat model (anyone who can reach the backend can read any student in the sheet, which is acceptable only for anonymized test data), the rule that the backend must not be exposed on a public URL, how to enable it locally (`AUTH_MODE=dev`), and how 7.9 replaces `get_current_student_id`.
- Update the identity section of `docs/dashboard_api.md` and the `AUTH_MODE` comment in `.env.example` to mention the login route.
- A short README note that this mode is for anonymized data only.

## Tests
Follow the existing patterns in `backend/app/tests/api/test_dashboard_and_eligible.py` (settings override and test client). Use fakes. Cover:
- A valid ID returns 200 with the expected fields, and an ID with leading zeros works (for example `000000101`).
- Malformed (too short, letters, empty) and unknown IDs return identical 401 responses (compare the full body, not only the status).
- `AUTH_MODE=none` returns 404 `feature_disabled`.
- A CORS preflight for `POST /api/v1/auth/demo-login` and for a dashboard route, with `Access-Control-Request-Headers: x-student-id` and an allowed origin, lists `X-Student-Id` in `Access-Control-Allow-Headers`.
- With captured logs, a successful, an unknown and a malformed login never write the full ID.
- The existing production and staging guard test still passes.
Run the existing tests, `flake8` and `mypy` the way CI does.

## Local check
If a seeded or test database is available, start the backend with `AUTH_MODE=dev` and report the real results of:
- Login with a valid ID, a valid ID with leading zeros, an unknown ID and a malformed ID.
- A dashboard request with `X-Student-Id` for the same ID.
- With `AUTH_MODE=none`: login returns 404 and the dashboard returns 401.
Use only IDs from demo or seed data. Do not load the doctor's spreadsheet into the repo. If no database is available, say so and mark this part "not verified".

## Acceptance criteria
- [ ] A valid ID, including one with leading zeros, returns 200.
- [ ] Malformed and unknown IDs return identical 401 responses.
- [ ] With `AUTH_MODE=none` the route returns 404.
- [ ] A CORS preflight that lists `X-Student-Id` is allowed (tested).
- [ ] No full student ID appears in captured logs (tested).
- [ ] `docs/security.md` exists, and the README and `.env.example` mention the mode.

## Final report
PR link, files changed, which assumptions held and which did not, decisions made, test and lint results, local check results, and anything not verified.
