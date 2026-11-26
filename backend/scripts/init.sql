-- =============================================================================
-- Smart Campus - PostgreSQL initialization
-- Executed automatically by the postgres image on FIRST startup only
-- (i.e. when the postgres_data volume is empty).
--
-- The entrypoint runs this file with `psql -v ON_ERROR_STOP=1` against
-- $POSTGRES_DB, so any error aborts initialization. Every statement is
-- idempotent (IF NOT EXISTS) so the script can also be re-applied manually:
--   docker exec -i smartcampus-postgres psql -U campus_admin -d smartcampus_db < backend/scripts/init.sql
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Extensions
-- -----------------------------------------------------------------------------
-- pgvector: `vector` type, distance operators (<->, <=>, <#>) and HNSW/IVFFlat.
CREATE EXTENSION IF NOT EXISTS vector;

-- gen_random_uuid() is built into core since PostgreSQL 13; pgcrypto is
-- enabled for portability with older servers and for digest()/hashing helpers.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- 2. Vector & memory tuning
-- -----------------------------------------------------------------------------
-- maintenance_work_mem: memory available to CREATE INDEX / REINDEX. HNSW builds
--   are dramatically faster when the whole graph fits in memory; if it does not,
--   pgvector emits "hnsw graph no longer fits into maintenance_work_mem" and
--   falls back to a much slower on-disk build.
-- hnsw.ef_search: size of the dynamic candidate list at query time
--   (pgvector default 40). 100 gives high recall while keeping latency low.
--   Must be >= the LIMIT of a query, otherwise fewer rows are returned.
--
-- SET applies to this init session (the index build below). ALTER DATABASE
-- persists both values as defaults for every future connection to this DB.
-- The server-wide defaults are also passed as `-c` flags in docker-compose.yml.
SET maintenance_work_mem = '256MB';
SET hnsw.ef_search = 100;

DO $$
BEGIN
    EXECUTE format('ALTER DATABASE %I SET maintenance_work_mem = %L', current_database(), '256MB');
    EXECUTE format('ALTER DATABASE %I SET hnsw.ef_search = %L', current_database(), '100');
END
$$;

-- -----------------------------------------------------------------------------
-- 3. Vector store: generic unstructured document chunks for the RAG pipeline
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS document_embeddings (
    id          UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Raw text of the chunk that was embedded (returned as LLM context).
    content     TEXT         NOT NULL,
    -- Flexible attributes used for filtering/citations, e.g.
    -- {"source": "handbook.pdf", "page": 12, "department": "CS",
    --  "category": "advising", "course_codes": ["CSCI101"]}
    metadata    JSONB        NOT NULL DEFAULT '{}'::jsonb,
    -- 1536 dims = OpenAI text-embedding-3-small / text-embedding-ada-002.
    embedding   vector(1536) NOT NULL,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE  document_embeddings           IS 'RAG chunk store: text chunks, JSONB metadata and 1536-d embeddings.';
COMMENT ON COLUMN document_embeddings.content   IS 'Raw document text chunk that was embedded.';
COMMENT ON COLUMN document_embeddings.metadata  IS 'Source document, page, department, category, course codes, etc.';
COMMENT ON COLUMN document_embeddings.embedding IS 'Embedding vector (1536 dims, cosine distance).';

-- -----------------------------------------------------------------------------
-- 4. Indexes
-- -----------------------------------------------------------------------------
-- HNSW approximate nearest-neighbour index using cosine distance.
-- Queries must use the matching operator to hit this index:
--   ORDER BY embedding <=> $1 LIMIT k
--   m = 16               -> max graph connections per node (pgvector default)
--   ef_construction = 128 -> build-time candidate list (default 64); higher
--                            yields a better-quality graph / recall at the cost
--                            of slower builds.
CREATE INDEX IF NOT EXISTS idx_document_embeddings_hnsw
    ON document_embeddings
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 128);

-- GIN index on metadata for fast containment filtering combined with vector
-- ranking. jsonb_path_ops is smaller/faster than the default jsonb_ops but only
-- supports @>, @? and @@ — so filter with containment:
--   WHERE metadata @> '{"department": "CS"}'
CREATE INDEX IF NOT EXISTS idx_document_embeddings_metadata_gin
    ON document_embeddings
    USING gin (metadata jsonb_path_ops);

COMMIT;
