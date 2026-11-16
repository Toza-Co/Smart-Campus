-- 0002_catalog: grade scale, course catalog, course codes and identity provenance
--
-- OVERVIEW
-- The reference tables everything else points at. Migrations run once each
-- (see schema_migrations and store.apply_migration). This file is the baseline
-- for a fresh database; later changes belong in a new numbered migration.
--
-- grade_scale  grade letter to quality points. quality_points is NULL for results
--              without points (P, W, TR). counts_in_gpa says whether the grade
--              enters GPA. is_passing says whether credits are earned. The rows
--              themselves are seeded by scripts/repeatable/R001_grade_scale.sql
--
-- COURSES AND COURSE CODES
-- A course and a course code are different things. One course can be known by
-- several codes: the catalog code, a registrar spelling (CSCI 205 for CSC 205),
-- a cross-listed code from another department, or a program-specific code
-- (MATH 211I for the AI program).
--
--   courses          one row per course. course_id is the stable identifier used
--                    by prerequisites, degree requirements and enrollments.
--                    canonical_code is the code used to decide whether two codes
--                    are the same course. is_stub marks a course created only
--                    because a transcript or prerequisite referenced a code the
--                    catalog did not contain.
--   course_codes     every accepted code, mapped to its course. Exactly one code
--                    per course is primary (enforced by a partial unique index
--                    and the trigger at the end of this file). program_code is
--                    set for program-specific variants, for example 'AI' for a
--                    code ending in I.
--   course_relations why two codes are one course: spelling identity, a program
--                    variant, a cross-listing or an explicit alias. Shared
--                    course_id is the join authority; this table is provenance.
--
-- The ingestion layer (app.services.course_registry) groups codes and maintains
-- these rows. A code that is not in the catalog still gets a course and a code
-- row, so foreign keys never fail and the loader report can list it as a stub.
--
-- courses.sub_type uses the same codes as enrollments.sub_type and is optional.
-- A course can have several components, so the component taken by a student is
-- recorded on the enrollment row.

CREATE TABLE grade_scale (
    grade          TEXT PRIMARY KEY,
    quality_points NUMERIC(4,2),
    counts_in_gpa  BOOLEAN NOT NULL DEFAULT TRUE,
    is_passing     BOOLEAN
);

CREATE TABLE courses (
    course_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    canonical_code  TEXT NOT NULL UNIQUE
        CHECK (canonical_code ~ '^[A-Z]{2,5} [0-9]{3,4}[A-Z]?$'),
    title           TEXT NOT NULL,
    sub_type        TEXT CHECK (sub_type IN ('LECT', 'TUT', 'LAB', 'PRAC', 'PROJ')),
    default_credits NUMERIC(5,2) NOT NULL DEFAULT 3.00 CHECK (default_credits >= 0),
    is_stub         BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE course_codes (
    code         TEXT PRIMARY KEY
        CHECK (code ~ '^[A-Z]{2,5} [0-9]{3,4}[A-Z]?$'),
    course_id    BIGINT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    is_primary   BOOLEAN NOT NULL DEFAULT FALSE,
    program_code TEXT CHECK (program_code IS NULL OR program_code ~ '^[A-Z]{2,5}$'),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- At most one primary code per course. The ingestion layer ensures at least one
-- exists for every course it writes.
CREATE UNIQUE INDEX uq_course_codes_one_primary
    ON course_codes(course_id) WHERE is_primary;

CREATE INDEX idx_course_codes_course ON course_codes(course_id);

CREATE INDEX idx_course_codes_program
    ON course_codes(program_code) WHERE program_code IS NOT NULL;

CREATE TABLE course_relations (
    left_code  TEXT NOT NULL REFERENCES course_codes(code) ON DELETE CASCADE,
    right_code TEXT NOT NULL REFERENCES course_codes(code) ON DELETE CASCADE,
    kind       TEXT NOT NULL
        CHECK (kind IN ('identity', 'program_variant', 'cross_list', 'explicit_alias')),
    source     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (left_code, right_code, kind),
    CHECK (left_code < right_code)
);

CREATE INDEX idx_course_relations_right ON course_relations(right_code);

-- Keep "exactly one primary code, and it is the canonical code" true for every
-- course that has codes. A course with zero codes is allowed only as a
-- short-lived merge state; sync_courses deletes such courses before it commits.
CREATE OR REPLACE FUNCTION assert_course_code_primary() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    cid       BIGINT;
    has_codes BOOLEAN;
    primaries INTEGER;
BEGIN
    FOR cid IN
        SELECT DISTINCT id
        FROM (
            SELECT CASE WHEN TG_OP = 'DELETE' THEN OLD.course_id
                        ELSE NEW.course_id END AS id
            UNION ALL
            SELECT OLD.course_id
            WHERE TG_OP = 'UPDATE' AND NEW.course_id <> OLD.course_id
        ) affected
        WHERE id IS NOT NULL
    LOOP
        -- During a merge the losing course is deleted after its codes move.
        IF NOT EXISTS (SELECT 1 FROM courses WHERE course_id = cid) THEN
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM course_codes WHERE course_id = cid
        ) INTO has_codes;
        IF NOT has_codes THEN
            CONTINUE;
        END IF;

        SELECT count(*) INTO primaries
        FROM course_codes
        WHERE course_id = cid AND is_primary;

        IF primaries <> 1 THEN
            RAISE EXCEPTION
                'course % must have exactly one primary code (found %)',
                cid, primaries;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM course_codes cc
            JOIN courses c ON c.course_id = cc.course_id
            WHERE cc.course_id = cid
              AND cc.is_primary
              AND cc.code = c.canonical_code
        ) THEN
            RAISE EXCEPTION
                'course % primary code must equal courses.canonical_code', cid;
        END IF;
    END LOOP;

    RETURN NULL;
END $$;

CREATE TRIGGER trg_course_code_primary
AFTER INSERT OR UPDATE OR DELETE ON course_codes
FOR EACH ROW EXECUTE FUNCTION assert_course_code_primary();
