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
   ```
   - **Frontend (React + Vite):** `http://localhost:3000`
   - **Backend API & Docs (FastAPI):** `http://localhost:8000/docs`
   - **PostgreSQL 16 + pgvector:** `localhost:5432`

### Persistent Volumes & Database Initialization
- **`smartcampus_postgres_data` (`postgres_data`):** Persists PostgreSQL database files across restarts.
  - **Important:** SQL scripts mounted into `/docker-entrypoint-initdb.d/` (`00-init.sql` and `01-campus_knowledge.sql`) are executed by the official PostgreSQL entrypoint **only when the data volume is empty** (first initialization). If you modify initialization scripts or need to re-initialize a database that already has a populated volume, either run migrations manually (`psql "$DATABASE_URL" -f backend/scripts/migrations/0001_campus_knowledge.sql`) or wipe the volume with `docker compose down -v`.
- **`smartcampus_hf_cache` (`hf_cache`):** Mounted at `/home/appuser/.cache/huggingface` (`HF_HOME`) with non-root ownership (`appuser`, UID `1001`) so the ~2 GB `BAAI/bge-m3` embedding model is downloaded once and reused across container restarts.

### Note on Removed Services
The computer-vision (parking) service was removed from the repository on 2026-10-22. It can be restored from commit `5a648c31f3e1626c0fcd12809bc9649447efdb43` (`git checkout 5a648c31f3e1626c0fcd12809bc9649447efdb43 -- cv_service/`).

## Continuous Integration (CI)

GitHub Actions workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs two parallel jobs on pushes to `main` and `test` and on pull requests targeting `main`, `test`, and `DevOps-track`:

| Job ID | Required Status Check Name | What It Checks |
| :--- | :--- | :--- |
| `lint-and-test` | **`Lint & Test Backend`** | Python 3.11 (with `pip` cache), `pgvector/pgvector:pg16` service container, `black --check`, `flake8`, `mypy --ignore-missing-imports`, and `pytest` with `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` (plus a log guard verifying zero Hugging Face model downloads). |
| `frontend` | **`frontend`** | Node.js 20 LTS (with `npm` and build caches), `npm ci`, `npm run lint` (ESLint), and `npm run build` (production bundle). |

### Running CI Checks Locally

**Backend (from repository root):**
```bash
black --check backend/
flake8 backend/ --max-line-length=88 --extend-ignore=E203,W503
mypy backend/app/ --ignore-missing-imports
PYTHONPATH=backend HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 pytest backend/
```

**Frontend (from `frontend/`):**
```bash
cd frontend
npm ci
npm run lint
VITE_API_BASE_URL=http://localhost:8000 NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build
```
