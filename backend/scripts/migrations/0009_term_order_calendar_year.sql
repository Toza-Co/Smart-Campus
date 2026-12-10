-- =============================================================================
-- Smart Campus - calendar-year term order
--
-- terms.term_order used to be year * 10 + 1 (FALL) / 2 (SPRG) / 3 (SUMMER),
-- which assumed the export's year was the academic-year start. It is the
-- calendar year (Spring 2025 = 2025SPRG comes before Fall 2025 = 2025FALL), so
-- 2025FALL sorted before 2025SPRG and the views picked the wrong "latest"
-- attempt for same-year repeats. The loader now writes
-- year * 10 + 1 (SPRG) / 2 (SUMMER) / 3 (FALL); this renumbers existing rows
-- the same way and fixes academic_year ('2025-2026' for 2025FALL, '2024-2025'
-- for 2025SPRG and 2025SUMMER).
--
-- term_id stays the same, so enrollments and term_summaries are untouched. The
-- views read term_order at query time and need no change.
--
-- Idempotent: the target values are a pure function of term_id. The first
-- UPDATE moves every row to a negative value so the UNIQUE constraint on
-- term_order cannot collide while the new values are written.
-- =============================================================================

UPDATE terms SET term_order = -term_order WHERE term_order > 0;

UPDATE terms
SET term_order = CAST(LEFT(term_id, 4) AS integer) * 10
        + CASE season WHEN 'SPRG' THEN 1 WHEN 'SUMMER' THEN 2 WHEN 'FALL' THEN 3 END,
    academic_year = CASE season
        WHEN 'FALL' THEN LEFT(term_id, 4) || '-' || (CAST(LEFT(term_id, 4) AS integer) + 1)
        ELSE (CAST(LEFT(term_id, 4) AS integer) - 1) || '-' || LEFT(term_id, 4)
    END;
