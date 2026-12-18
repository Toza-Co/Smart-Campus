-- =============================================================================
-- Smart Campus - source label for campus_knowledge (Task 2.16, #178)
--
-- campus_knowledge held only document chunks (bylaws, guidelines). Task 2.16
-- adds reviewed past internship Q&A pairs from Teams as a separate retrieval
-- source, so every row now says where it comes from:
--
--   source_type   'document' (default; every existing row) or 'teams_qa'
--   source_month  'YYYY-MM' of a Teams Q&A pair; NULL for documents. Only the
--                 month is stored: citations must not show finer dates.
--
-- Existing rows keep behaving exactly as before: on PostgreSQL 11+ a constant
-- DEFAULT is a catalog-only change, the HNSW index is untouched, and
-- document ingestion (app/ingestion/store.py) does not name these columns, so
-- its rows keep the 'document' default.
-- =============================================================================

ALTER TABLE campus_knowledge
    ADD COLUMN IF NOT EXISTS source_type text NOT NULL DEFAULT 'document';

ALTER TABLE campus_knowledge
    ADD COLUMN IF NOT EXISTS source_month text;

ALTER TABLE campus_knowledge
    DROP CONSTRAINT IF EXISTS campus_knowledge_source_type_check;
ALTER TABLE campus_knowledge
    ADD CONSTRAINT campus_knowledge_source_type_check
    CHECK (source_type IN ('document', 'teams_qa'));

ALTER TABLE campus_knowledge
    DROP CONSTRAINT IF EXISTS campus_knowledge_source_month_check;
ALTER TABLE campus_knowledge
    ADD CONSTRAINT campus_knowledge_source_month_check
    CHECK (source_month IS NULL OR source_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$');

CREATE INDEX IF NOT EXISTS campus_knowledge_source_type_idx
    ON campus_knowledge (source_type);
