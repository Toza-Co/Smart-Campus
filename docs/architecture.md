# Smart Campus Architecture Overview

Smart Campus is a bilingual (Arabic/English) academic assistant and campus platform for Nile University.

## Core Components

- **Database (`postgres`):** PostgreSQL 16 with `pgvector` (`pgvector/pgvector:pg16`) storing the relational academic catalog, prerequisite CNF rules, degree plans, student transcripts, multi-turn chat sessions/messages, and the `campus_knowledge` HNSW vector store (`vector(1024)`).
- **Database Migration Runner (`migrate`):** One-shot service (`python -m app.db.migrate`) that applies versioned SQL migrations (`backend/scripts/migrations/`) tracked by SHA-256 checksums in `schema_migrations` and repeatable scripts (`backend/scripts/repeatable/`).
- **Backend API (`backend`):** FastAPI (Python 3.11, `asyncpg`, `pydantic-settings`) providing RAG ingestion and retrieval (`BAAI/bge-m3` on CPU cached in `smartcampus_hf_cache`), provider-agnostic LLM streaming over Server-Sent Events (`POST /api/v1/chat`), and academic advising/dashboard endpoints.
- **Frontend (`frontend`):** React 19 + Vite 8 web application serving the academic dashboard, study plan, regulations, and streaming AI assistant chat interface.

## Deferred / Removed Components

The computer-vision service was removed from the repository on 2026-10-22; restore it from commit 5a648c31f3e1626c0fcd12809bc9649447efdb43 with `git checkout 5a648c31f3e1626c0fcd12809bc9649447efdb43 -- cv_service/`.
