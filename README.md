# Smart-Campus
Smart Campus is an integrated operating system designed to centralize academic support and physical campus monitoring. The platform pairs an intelligent, citation-grounded conversational agent with an edge Computer Vision monitoring pipeline within a containerized microservices ecosystem.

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
