-- =============================================================================
-- 0005_transcript: students, terms, enrollments, test_scores, term_summaries,
--                  v_transcript, v_term_gpa
--
-- PURPOSE
--   Task 2.12 - Transcript schema reconciliation. Ports the student transcript
--   tables and GPA views from the legacy SQLite prototype (backend/scripts/schema.sql)
--   into PostgreSQL 16 and reconciles them with the catalog and grading tables
--   already created by 0002_academic_core.sql.
--
-- DOWNSTREAM DEPENDENCIES
--   * Academic advising services and degree-audit tools read student enrollments,
--     term summaries, and GPA projections via v_transcript and v_term_gpa.
--   * app.services.prereq_eligibility evaluates completed courses and grades
--     against grade_scale.
--   * Task 7.9 (Authentication) will later decide how users (0004_chat_persistence)
--     link to students(student_id). No foreign key between users and students is
--     added here.
--
-- HOW IT RUNS
--   Executed after 0001-0004 by app.ingestion.store.apply_migration (and psql).
--   Every statement is idempotent (CREATE TABLE IF NOT EXISTS, CREATE INDEX IF
--   NOT EXISTS, ALTER TABLE ... ADD COLUMN IF NOT EXISTS, CREATE OR REPLACE VIEW,
--   COMMENT ON). Note: store._split_statements splits on every semicolon, so
--   comments and string literals must never contain semicolons, and BEGIN/COMMIT
--   or DO blocks are not used.
--
-- RELATIONSHIPS
--   students 1--n enrollments n--1 terms
--   courses  1--n enrollments n--1 grade_scale (from 0002_academic_core.sql)
--   students 1--n test_scores
--   students 1--n term_summaries n--1 terms
--   All student-owned child tables (enrollments, test_scores, term_summaries)
--   reference students(student_id) with ON DELETE CASCADE.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 0. Reconcile shared tables from 0002_academic_core.sql
--    0002_academic_core.sql already defines grade_scale(grade, quality_points,
--    counts_in_gpa) and courses(course_code, title, sub_type, default_credits).
--    We do NOT recreate them here. These idempotent ALTER TABLE guards ensure
--    the transcript columns exist even if an older 0002 version ran first.
-- -----------------------------------------------------------------------------
ALTER TABLE grade_scale
    ADD COLUMN IF NOT EXISTS counts_in_gpa BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE courses
    ADD COLUMN IF NOT EXISTS sub_type TEXT CHECK (sub_type IN ('Lecture', 'Tutorial'));

-- -----------------------------------------------------------------------------
-- 1. students
--    Core student profile record for academic transcripts.
--    NOTE: Linking authenticated users (users.id in 0004_chat_persistence.sql)
--    to students(student_id) is deferred to Task 7.9 (authentication).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS students (
    student_id      INTEGER PRIMARY KEY,  -- university student identifier
    full_name       TEXT    NOT NULL,     -- student full legal or display name
    previous_school TEXT    NULL,         -- high school or transfer institution
    program         TEXT    NULL,         -- degree program or school (e.g. 'ITCS')
    major           TEXT    NULL,         -- declared major or track (e.g. 'CS')
    degree_awarded  TEXT    NULL          -- NULL until degree is conferred
);

COMMENT ON TABLE students IS
    'Student profile records owning transcript enrollments, test scores, and term summaries (link to users deferred to Task 7.9)';
COMMENT ON COLUMN students.student_id IS
    'Primary student identifier referenced by enrollments, test_scores, and term_summaries';
COMMENT ON COLUMN students.full_name IS
    'Full name of the student';
COMMENT ON COLUMN students.program IS
    'Academic school or degree program (e.g. ITCS)';
COMMENT ON COLUMN students.major IS
    'Declared major or specialization track';
COMMENT ON COLUMN students.degree_awarded IS
    'Conferred degree title, or NULL while the student is still enrolled';

-- -----------------------------------------------------------------------------
-- 2. terms
--    Academic calendar terms ordered chronologically by term_order so window
--    functions in v_term_gpa and transcript queries can sort deterministically.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS terms (
    term_id       TEXT    PRIMARY KEY,                                    -- e.g. '2023FALL'
    academic_year TEXT    NOT NULL,                                       -- e.g. '2023-2024'
    season        TEXT    NOT NULL CHECK (season IN ('Fall', 'Spring', 'Summer')),
    term_order    INTEGER NOT NULL UNIQUE                                 -- ascending chronological order
);

COMMENT ON TABLE terms IS
    'Academic terms with an ascending chronological term_order for cumulative GPA calculation';
COMMENT ON COLUMN terms.term_id IS
    'Canonical term code such as 2023FALL or 2024SPRING';
COMMENT ON COLUMN terms.academic_year IS
    'Academic year span such as 2023-2024';
COMMENT ON COLUMN terms.season IS
    'Academic season restricted to Fall, Spring, or Summer';
COMMENT ON COLUMN terms.term_order IS
    'Unique ascending integer defining chronological term sequence';

-- -----------------------------------------------------------------------------
-- 3. enrollments
--    Core transcript fact table recording each course attempt per student and
--    term. References courses(course_code) and grade_scale(grade) from 0002.
--    Uniqueness rule: UNIQUE (student_id, term_id, course_code, sub_type)
--    prevents duplicate entries for the same course component in the same term
--    while allowing:
--      1. Lecture + Tutorial components of the same course in the same term
--      2. Course retakes/repeats in a later term (different term_id)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrollments (
    enrollment_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    student_id        INTEGER      NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    term_id           TEXT         NOT NULL REFERENCES terms(term_id),
    course_code       TEXT         NOT NULL REFERENCES courses(course_code),
    sub_type          TEXT         NULL CHECK (sub_type IN ('Lecture', 'Tutorial')),
    grade             TEXT         NULL REFERENCES grade_scale(grade),
    credits_attempted NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (credits_attempted >= 0),
    credits_earned    NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (credits_earned >= 0),
    quality_points    NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (quality_points >= 0),
    is_transfer       BOOLEAN      NOT NULL DEFAULT FALSE,
    UNIQUE (student_id, term_id, course_code, sub_type)
);

COMMENT ON TABLE enrollments IS
    'Per-term student course enrollments referencing 0002 courses and grade_scale';
COMMENT ON COLUMN enrollments.enrollment_id IS
    'Surrogate BIGINT identity primary key';
COMMENT ON COLUMN enrollments.student_id IS
    'Enrolled student (references students.student_id with ON DELETE CASCADE)';
COMMENT ON COLUMN enrollments.term_id IS
    'Term in which the course was taken (references terms.term_id)';
COMMENT ON COLUMN enrollments.course_code IS
    'Catalog course code (references courses.course_code from 0002_academic_core.sql)';
COMMENT ON COLUMN enrollments.sub_type IS
    'Component type restricted to Lecture or Tutorial';
COMMENT ON COLUMN enrollments.grade IS
    'Letter grade earned (references grade_scale.grade from 0002_academic_core.sql), or NULL if in progress or ungraded tutorial';
COMMENT ON COLUMN enrollments.credits_attempted IS
    'Non-negative credit hours attempted in this enrollment row';
COMMENT ON COLUMN enrollments.credits_earned IS
    'Non-negative credit hours earned in this enrollment row';
COMMENT ON COLUMN enrollments.quality_points IS
    'Non-negative quality points earned (credits_attempted * grade_scale.quality_points)';
COMMENT ON COLUMN enrollments.is_transfer IS
    'TRUE when the row represents transfer credit excluded from institutional GPA';

-- -----------------------------------------------------------------------------
-- 4. test_scores
--    Standardized, admission, or placement test results per student.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS test_scores (
    test_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    student_id INTEGER      NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    test_name  TEXT         NOT NULL,
    test_date  DATE         NULL,
    score      NUMERIC(5,2) NULL CHECK (score IS NULL OR score >= 0)
);

COMMENT ON TABLE test_scores IS
    'Placement and standardized test scores associated with a student';
COMMENT ON COLUMN test_scores.test_id IS
    'Surrogate BIGINT identity primary key';
COMMENT ON COLUMN test_scores.student_id IS
    'Student who took the test (references students.student_id with ON DELETE CASCADE)';
COMMENT ON COLUMN test_scores.test_date IS
    'Date on which the test was administered';
COMMENT ON COLUMN test_scores.score IS
    'Non-negative numeric score achieved on the test';

-- -----------------------------------------------------------------------------
-- 5. term_summaries
--    Denormalized per-student, per-term credit and GPA snapshot.
--    Fixes the legacy SQLite PK bug by using PRIMARY KEY (student_id, term_id)
--    so multiple students can store a summary for the same term.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS term_summaries (
    student_id            INTEGER      NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    term_id               TEXT         NOT NULL REFERENCES terms(term_id),
    -- Figures for this term alone
    attempted_credits     NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (attempted_credits >= 0),
    earned_credits        NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (earned_credits >= 0),
    total_credits         NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (total_credits >= 0),
    gpa_credits           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (gpa_credits >= 0),
    transfer_credits      NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (transfer_credits >= 0),
    quality_points        NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (quality_points >= 0),
    term_gpa              NUMERIC(4,2) NULL CHECK (term_gpa IS NULL OR term_gpa >= 0),
    -- Cumulative figures through this term
    cum_attempted_credits NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (cum_attempted_credits >= 0),
    cum_earned_credits    NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (cum_earned_credits >= 0),
    cum_total_credits     NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (cum_total_credits >= 0),
    cum_gpa_credits       NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (cum_gpa_credits >= 0),
    cum_transfer_credits  NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (cum_transfer_credits >= 0),
    cum_quality_points    NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_quality_points >= 0),
    cum_gpa               NUMERIC(4,2) NULL CHECK (cum_gpa IS NULL OR cum_gpa >= 0),
    PRIMARY KEY (student_id, term_id)
);

COMMENT ON TABLE term_summaries IS
    'Per-student, per-term credit and GPA snapshot keyed by (student_id, term_id)';
COMMENT ON COLUMN term_summaries.student_id IS
    'Student who owns this term summary (references students.student_id with ON DELETE CASCADE)';
COMMENT ON COLUMN term_summaries.term_id IS
    'Academic term summarized by this row (references terms.term_id)';
COMMENT ON COLUMN term_summaries.term_gpa IS
    'Term GPA rounded to two decimal places, or NULL if gpa_credits is zero';
COMMENT ON COLUMN term_summaries.cum_gpa IS
    'Cumulative GPA through this term rounded to two decimal places, or NULL if cum_gpa_credits is zero';

-- -----------------------------------------------------------------------------
-- Indexes
-- -----------------------------------------------------------------------------

-- Serves per-student transcript and term-level enrollment lookups
-- (WHERE student_id = $1 AND term_id = $2, or WHERE student_id = $1) and covers
-- the student_id foreign key for ON DELETE CASCADE.
CREATE INDEX IF NOT EXISTS idx_enroll_student_term
    ON enrollments (student_id, term_id);

-- Serves course-roster and course-history queries (WHERE course_code = $1)
-- and covers the course_code foreign key.
CREATE INDEX IF NOT EXISTS idx_enroll_course
    ON enrollments (course_code);

-- Serves term-wide enrollment aggregations (WHERE term_id = $1).
CREATE INDEX IF NOT EXISTS idx_enroll_term
    ON enrollments (term_id);

-- Serves loading all test scores for a student and covers ON DELETE CASCADE.
CREATE INDEX IF NOT EXISTS idx_test_scores_student
    ON test_scores (student_id);

-- -----------------------------------------------------------------------------
-- Views
-- -----------------------------------------------------------------------------

-- Human-readable transcript joining enrollments with terms, courses, and
-- grade_scale. PostgreSQL views do not guarantee row ordering, so ORDER BY is
-- omitted and student_id + term_order are exposed for callers to filter/sort.
CREATE OR REPLACE VIEW v_transcript AS
SELECT
    e.student_id,
    t.term_id,
    t.academic_year,
    t.season,
    t.term_order,
    c.course_code,
    c.title           AS course_title,
    e.sub_type,
    e.grade,
    e.credits_attempted,
    e.credits_earned,
    e.quality_points,
    e.is_transfer,
    gs.quality_points AS grade_qp_per_credit,
    gs.counts_in_gpa
FROM enrollments e
JOIN terms       t  ON t.term_id     = e.term_id
JOIN courses     c  ON c.course_code = e.course_code
LEFT JOIN grade_scale gs ON gs.grade = e.grade;

COMMENT ON VIEW v_transcript IS
    'Joined student transcript view exposing student_id and term_order without an internal ORDER BY';

-- Compute term and cumulative GPA directly from enrollments over chronological
-- term_order. Courses with counts_in_gpa IS NOT TRUE or is_transfer IS TRUE are
-- excluded from gpa_credits and qp.
CREATE OR REPLACE VIEW v_term_gpa AS
WITH term_stats AS (
    SELECT
        e.student_id,
        e.term_id,
        t.term_order,
        SUM(e.credits_attempted)                                                 AS attempted,
        SUM(e.credits_earned)                                                    AS earned,
        SUM(CASE WHEN gs.counts_in_gpa IS TRUE AND e.is_transfer IS NOT TRUE
                 THEN e.credits_attempted ELSE 0 END)                            AS gpa_credits,
        SUM(CASE WHEN gs.counts_in_gpa IS TRUE AND e.is_transfer IS NOT TRUE
                 THEN e.quality_points    ELSE 0 END)                            AS qp,
        SUM(CASE WHEN e.is_transfer IS TRUE
                 THEN e.credits_earned    ELSE 0 END)                            AS transfer
    FROM enrollments e
    JOIN terms       t  ON t.term_id = e.term_id
    LEFT JOIN grade_scale gs ON gs.grade = e.grade
    GROUP BY e.student_id, e.term_id, t.term_order
)
SELECT
    ts.student_id,
    ts.term_id,
    ts.attempted,
    ts.earned,
    ts.gpa_credits,
    ts.qp,
    ts.transfer,
    CASE WHEN ts.gpa_credits > 0
         THEN ROUND((ts.qp / ts.gpa_credits)::numeric, 2)
         ELSE NULL END AS term_gpa,
    SUM(ts.attempted)   OVER w AS cum_attempted,
    SUM(ts.earned)      OVER w AS cum_earned,
    SUM(ts.gpa_credits) OVER w AS cum_gpa_credits,
    SUM(ts.qp)          OVER w AS cum_qp,
    SUM(ts.transfer)    OVER w AS cum_transfer,
    CASE WHEN SUM(ts.gpa_credits) OVER w > 0
         THEN ROUND((SUM(ts.qp) OVER w / SUM(ts.gpa_credits) OVER w)::numeric, 2)
         ELSE NULL END AS cum_gpa
FROM term_stats ts
WINDOW w AS (PARTITION BY ts.student_id
             ORDER BY ts.term_order
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW);

COMMENT ON VIEW v_term_gpa IS
    'Windowed per-term and cumulative GPA view computed from enrollments, terms, and grade_scale';
