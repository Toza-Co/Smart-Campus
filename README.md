# Smart-Campus
Smart Campus is an integrated operating system designed to centralize academic support and campus services within a containerized microservices ecosystem powered by a citation-grounded conversational agent.

## Running Locally with Docker Compose

### Quick Start
1. Copy the environment template to `.env`:
   ```bash
   cp .env.example .env
   ```
   The default placeholder values in `.env.example` are pre-configured for local development.
2. Build and start all services in detached mode:
   ```bash
   docker compose up --build -d
   ```
3. Check service health:
   ```bash
   docker compose ps
   curl -f http://localhost:8000/api/v1/health
   curl -i http://localhost:8000/api/v1/health/ready   # 503 until bge-m3 is loaded
   ```
   `/api/v1/health` only checks the database. The embedding model loads in the
   background after startup; `/api/v1/health/ready` turns 200 once it is ready
   (see [docs/embedder_warmup.md](docs/embedder_warmup.md)).
   - **Frontend (React + Vite):** `http://localhost:3000`
   - **Backend API & Docs (FastAPI):** `http://localhost:8000/docs`
   - **PostgreSQL 16 + pgvector:** `localhost:5432`

### Persistent Volumes & Database Initialization
- **`smartcampus_postgres_data` (`postgres_data`):** Persists PostgreSQL database files across restarts.
  - **Important:** `/docker-entrypoint-initdb.d/00-init.sql` runs only when the data volume is empty (first initialization) to enable the `vector` extension. All versioned migrations (`backend/scripts/migrations/0001`–`0008`) and repeatable scripts (`backend/scripts/repeatable/R001`–`R002`) are applied automatically on startup by the `migrate` service (`python -m app.db.migrate`, or manually via `docker compose run --rm migrate`) and tracked by SHA-256 checksum in `schema_migrations`. Never edit an already-applied migration; always add a new migration number (or wipe a stale pre-runner local volume once with `docker compose down -v`).
- **`smartcampus_hf_cache` (`hf_cache`):** Mounted at `/home/appuser/.cache/huggingface` (`HF_HOME`) with non-root ownership (`appuser`, UID `1001`) so the ~2 GB `BAAI/bge-m3` embedding model is downloaded once and reused across container restarts. Do not set `HF_HUB_OFFLINE=1` on first boot before the cache volume is populated.

## Demo Data

A deterministic, synthetic dataset of 48 named students, their transcripts,
terms and sample chat sessions can be loaded with:

```bash
docker compose exec backend python -m app.seeds.seed_demo --dry-run
docker compose exec backend python -m app.seeds.seed_demo
```

The loader is idempotent and uses reserved student ids and demo-only email
addresses. See [docs/demo_data.md](docs/demo_data.md) for the student list,
edge cases, GPA verification queries and safety rules.

Student-facing academic endpoints: dashboard and eligible courses in
[docs/dashboard_api.md](docs/dashboard_api.md), full transcript with the per-term
GPA series in [docs/transcript_api.md](docs/transcript_api.md), and the aggregate
student-data coverage and quality audit in
[docs/dashboard_data_coverage.md](docs/dashboard_data_coverage.md).

### Demo student-ID login (anonymized data only)

With `AUTH_MODE=dev` in `.env`, `POST /api/v1/auth/demo-login` lets a student
"log in" by typing a 9-digit ID (no password); the frontend then sends it as
`X-Student-Id`. This is identification, not authentication: use it **only with
anonymized or demo data** and never on a public URL. `AUTH_MODE` defaults to
`none`. See [docs/security.md](docs/security.md).

## Continuous Integration (CI)

GitHub Actions workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (`Smart Campus CI`) runs the backend test suite on pushes to `main` and `test` and on pull requests targeting `main` and `test`:

| Job ID | Required Status Check Name | What It Checks |
| :--- | :--- | :--- |
| `backend` | **`Test Backend`** | Python 3.11 (with `pip` cache on `backend/requirements.txt` and CPU-only PyTorch wheels), `pgvector/pgvector:pg16` service container, and `pytest backend/` with `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` plus a post-test log guard verifying zero Hugging Face / `bge-m3` model downloads. |

> **Note:** The `frontend` (`Build Frontend`) CI job was intentionally removed while the frontend team aligns on lint and build checks, and will be re-added later.

### Running CI Checks Locally

**Backend (from repository root):**
```bash
black --check backend
flake8 backend
mypy backend/app/ --ignore-missing-imports
PYTHONPATH=backend HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 pytest backend/
```
