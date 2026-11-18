-- =============================================================================
-- Smart Campus - page citation metadata for campus_knowledge
--
-- These columns were briefly folded into 0001_campus_knowledge.sql.  They are
-- a separate migration again so that databases which already applied the
-- original 0001 keep its checksum.  The number is 0008 because 0007 is
-- reserved on another branch; the runner does not require contiguous numbers.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS is safe on databases where the columns
-- already exist, including ones that ran the folded 0001.
-- =============================================================================

ALTER TABLE campus_knowledge
    ADD COLUMN IF NOT EXISTS page_start int;   -- first PDF page of the chunk

ALTER TABLE campus_knowledge
    ADD COLUMN IF NOT EXISTS page_end int;     -- last PDF page of the chunk
