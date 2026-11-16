-- =============================================================================
-- Smart Campus - campus_knowledge table (RAG knowledge store)
--
-- Idempotent: safe to run multiple times (IF [NOT] EXISTS / IF NOT EXISTS).
-- The embedding dimension below matches settings.EMBEDDING_DIM and MUST match
-- the output dimension of BAAI/bge-m3. Do not change it here alone.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS campus_knowledge (
    chunk_id      text PRIMARY KEY,             -- stable id: "<source_file>#<index:04d>"
    domain        text NOT NULL CHECK (domain IN ('advising', 'internships')),
    department    text,
    academic_year text,                          -- e.g. '2024-2025'
    source_file   text NOT NULL,
    chunk_index   int  NOT NULL,
    content       text NOT NULL,                 -- ORIGINAL text, unmodified
    content_hash  text NOT NULL,                 -- sha256 of content
    language      text,                          -- 'ar' | 'en' | 'mixed'
    token_count   int  NOT NULL,
    embedding     vector(1024) NOT NULL,         -- bge-m3 dense embedding
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Approximate nearest-neighbour index for cosine similarity.
CREATE INDEX IF NOT EXISTS campus_knowledge_embedding_hnsw_idx
    ON campus_knowledge
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX IF NOT EXISTS campus_knowledge_domain_idx
    ON campus_knowledge (domain);

CREATE INDEX IF NOT EXISTS campus_knowledge_source_file_idx
    ON campus_knowledge (source_file);
