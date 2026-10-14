-- ============================================================
--  Transcript Database – Normalized Schema (DDL only)
--  DBMS: SQLite  (PRAGMA foreign_keys = ON)
-- ============================================================

PRAGMA foreign_keys = ON;

-- ────────────────────────────────────────────────────────────
-- 1. students
-- ────────────────────────────────────────────────────────────
CREATE TABLE students (
    student_id      INTEGER PRIMARY KEY,
    full_name       TEXT    NOT NULL,
    previous_school TEXT,
    program         TEXT,
    major           TEXT,
    degree_awarded  TEXT        -- NULL until degree is conferred
);

-- ────────────────────────────────────────────────────────────
-- 2. terms
-- ────────────────────────────────────────────────────────────
CREATE TABLE terms (
    term_id       TEXT    PRIMARY KEY,   -- e.g. '2023FALL'
    academic_year TEXT    NOT NULL,       -- e.g. '2023-2024'
    season        TEXT    NOT NULL CHECK (season IN ('Fall','Spring','Summer')),
    term_order    INTEGER NOT NULL UNIQUE -- ascending chronological order
);

-- ────────────────────────────────────────────────────────────
-- 3. courses  (catalog – one row per course code)
-- ────────────────────────────────────────────────────────────
CREATE TABLE courses (
    course_code     TEXT    PRIMARY KEY,
    title           TEXT    NOT NULL,
    sub_type        TEXT    CHECK (sub_type IN ('Lecture','Tutorial')),
    default_credits NUMERIC(5,2) NOT NULL DEFAULT 3.00
);

-- ────────────────────────────────────────────────────────────
-- 4. grade_scale  (lookup / reference table)
--    Populate with institution's grading policy before
--    inserting enrollments.
-- ────────────────────────────────────────────────────────────
CREATE TABLE grade_scale (
    grade          TEXT    PRIMARY KEY,
    quality_points NUMERIC(4,2),
    counts_in_gpa  INTEGER NOT NULL DEFAULT 1   -- 1 = true, 0 = false
);

-- ────────────────────────────────────────────────────────────
-- 5. enrollments  (core fact table)
-- ────────────────────────────────────────────────────────────
CREATE TABLE enrollments (
    enrollment_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id        INTEGER     NOT NULL REFERENCES students(student_id),
    term_id           TEXT        NOT NULL REFERENCES terms(term_id),
    course_code       TEXT        NOT NULL REFERENCES courses(course_code),
    sub_type          TEXT        CHECK (sub_type IN ('Lecture','Tutorial')),
    grade             TEXT        REFERENCES grade_scale(grade),
    credits_attempted NUMERIC(5,2) NOT NULL DEFAULT 0,
    credits_earned    NUMERIC(5,2) NOT NULL DEFAULT 0,
    quality_points    NUMERIC(6,2) NOT NULL DEFAULT 0,
    is_transfer       INTEGER     NOT NULL DEFAULT 0   -- 0 = false, 1 = true
);

CREATE INDEX idx_enroll_student ON enrollments(student_id);
CREATE INDEX idx_enroll_term    ON enrollments(term_id);
CREATE INDEX idx_enroll_course  ON enrollments(course_code);

-- ────────────────────────────────────────────────────────────
-- 6. test_scores
-- ────────────────────────────────────────────────────────────
CREATE TABLE test_scores (
    test_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(student_id),
    test_name  TEXT    NOT NULL,
    test_date  TEXT,           -- ISO-8601 date string
    score      NUMERIC(5,2)
);

-- ────────────────────────────────────────────────────────────
-- 7. term_summaries  (denormalized snapshot per term)
-- ────────────────────────────────────────────────────────────
CREATE TABLE term_summaries (
    term_id               TEXT PRIMARY KEY REFERENCES terms(term_id),
    student_id            INTEGER NOT NULL REFERENCES students(student_id),
    -- Figures for this term alone
    attempted_credits     NUMERIC(5,2) NOT NULL DEFAULT 0,
    earned_credits        NUMERIC(5,2) NOT NULL DEFAULT 0,
    total_credits         NUMERIC(5,2) NOT NULL DEFAULT 0,
    gpa_credits           NUMERIC(5,2) NOT NULL DEFAULT 0,
    transfer_credits      NUMERIC(5,2) NOT NULL DEFAULT 0,
    quality_points        NUMERIC(6,2) NOT NULL DEFAULT 0,
    term_gpa              NUMERIC(4,2),
    -- Cumulative figures through this term
    cum_attempted_credits NUMERIC(5,2) NOT NULL DEFAULT 0,
    cum_earned_credits    NUMERIC(5,2) NOT NULL DEFAULT 0,
    cum_total_credits     NUMERIC(5,2) NOT NULL DEFAULT 0,
    cum_gpa_credits       NUMERIC(5,2) NOT NULL DEFAULT 0,
    cum_transfer_credits  NUMERIC(5,2) NOT NULL DEFAULT 0,
    cum_quality_points    NUMERIC(6,2) NOT NULL DEFAULT 0,
    cum_gpa               NUMERIC(4,2)
);


-- ============================================================
--  VIEWS
-- ============================================================

-- Human-readable transcript joining enrollments with terms,
-- courses, and grade scale.
CREATE VIEW v_transcript AS
SELECT
    t.term_id,
    t.academic_year,
    t.season,
    c.course_code,
    c.title           AS course_title,
    e.sub_type,
    e.grade,
    e.credits_attempted,
    e.credits_earned,
    e.quality_points,
    e.is_transfer,
    gs.quality_points  AS grade_qp_per_credit,
    gs.counts_in_gpa
FROM enrollments e
JOIN terms       t  ON t.term_id    = e.term_id
JOIN courses     c  ON c.course_code = e.course_code
LEFT JOIN grade_scale gs ON gs.grade = e.grade
ORDER BY t.term_order, c.course_code;

-- Compute term and cumulative GPA directly from enrollments.
CREATE VIEW v_term_gpa AS
WITH term_stats AS (
    SELECTd
        e.student_id,
        e.term_id,
        t.term_order,
        SUM(e.credits_attempted)                                                  AS attempted,
        SUM(e.credits_earned)                                                     AS earned,
        SUM(CASE WHEN gs.counts_in_gpa = 1 THEN e.credits_attempted ELSE 0 END)  AS gpa_credits,
        SUM(CASE WHEN gs.counts_in_gpa = 1 THEN e.quality_points    ELSE 0 END)  AS qp,
        SUM(CASE WHEN e.is_transfer = 1    THEN e.credits_earned    ELSE 0 END)  AS transfer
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
         THEN ROUND(ts.qp / ts.gpa_credits, 2)
         ELSE NULL END AS term_gpa,
    SUM(ts.attempted)   OVER w AS cum_attempted,
    SUM(ts.earned)      OVER w AS cum_earned,
    SUM(ts.gpa_credits) OVER w AS cum_gpa_credits,
    SUM(ts.qp)          OVER w AS cum_qp,
    SUM(ts.transfer)    OVER w AS cum_transfer,
    CASE WHEN SUM(ts.gpa_credits) OVER w > 0
         THEN ROUND(SUM(ts.qp) OVER w / SUM(ts.gpa_credits) OVER w, 2)
         ELSE NULL END AS cum_gpa
FROM term_stats ts
WINDOW w AS (PARTITION BY ts.student_id
             ORDER BY ts.term_order
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW);
