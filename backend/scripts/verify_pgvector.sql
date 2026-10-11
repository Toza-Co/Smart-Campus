-- =============================================================================
-- Smart Campus - pgvector initialization verification
-- Read-only smoke test: all writes happen inside a transaction that is rolled
-- back, so it is safe to run against any environment.
--
-- Usage (PowerShell / bash):
--   Get-Content backend/scripts/verify_pgvector.sql | docker exec -i smartcampus-postgres psql -U campus_admin -d smartcampus_db
--   docker exec -i smartcampus-postgres psql -U campus_admin -d smartcampus_db < backend/scripts/verify_pgvector.sql
-- =============================================================================

\set ON_ERROR_STOP on

\echo '== 1. Extensions =='
SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector', 'pgcrypto') ORDER BY extname;

\echo '== 2. Effective tuning parameters =='
SELECT name, setting, unit
FROM pg_settings
WHERE name IN ('shared_buffers', 'work_mem', 'maintenance_work_mem')
ORDER BY name;

-- hnsw.ef_search is a pgvector GUC; it only appears in pg_settings after the
-- library is loaded in the session, so read it via current_setting() instead.
SELECT current_setting('hnsw.ef_search', true) AS "hnsw.ef_search";

\echo '== 2b. Per-database defaults persisted by init.sql (ALTER DATABASE ... SET) =='
SELECT d.datname, unnest(s.setconfig) AS setting
FROM pg_db_role_setting s
JOIN pg_database d ON d.oid = s.setdatabase
WHERE d.datname = current_database();

\echo '== 3. Table schema =='
\d document_embeddings

\echo '== 4. Indexes =='
\di idx_document_embeddings_*

BEGIN;

\echo '== 5. Dummy inserts (rolled back) =='
INSERT INTO document_embeddings (content, metadata, embedding) VALUES
    ('CS advising office hours',  '{"department": "CS",  "category": "advising"}',
        array_fill(0.1::real, ARRAY[1536])::vector),
    ('Internship fair schedule',  '{"department": "CS",  "category": "internships"}',
        (array_fill(0.1::real, ARRAY[768]) || array_fill(0.9::real, ARRAY[768]))::vector),
    ('Parking permit rules',      '{"department": "OPS", "category": "parking"}',
        array_fill(-0.1::real, ARRAY[1536])::vector);

\echo '== 6. Cosine distance (<=>): expect 0 (identical), ~0.2 (similar), 2 (opposite) =='
SELECT content,
       round((embedding <=> array_fill(0.1::real, ARRAY[1536])::vector)::numeric, 4) AS cosine_distance
FROM document_embeddings
ORDER BY embedding <=> array_fill(0.1::real, ARRAY[1536])::vector
LIMIT 3;

\echo '== 7. Planner uses HNSW + metadata filter (seqscan disabled to force index on tiny table) =='
SET LOCAL enable_seqscan = off;
SET LOCAL plan_cache_mode = force_generic_plan;  -- show $1, not a 1536-d literal
PREPARE knn(vector) AS
    SELECT id FROM document_embeddings ORDER BY embedding <=> $1 LIMIT 5;
EXPLAIN (COSTS OFF) EXECUTE knn(array_fill(0.1::real, ARRAY[1536])::vector);
DEALLOCATE knn;

EXPLAIN (COSTS OFF)
SELECT id FROM document_embeddings
WHERE metadata @> '{"department": "CS"}';

ROLLBACK;

\echo '== Verification complete =='
