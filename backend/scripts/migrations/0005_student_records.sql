-- 0005_student_records: students, terms, enrollments, test scores, term summaries
--
-- OVERVIEW
-- Written by app.ingestion.load_student_records. The transcript views live in
-- scripts/repeatable/R002_views.sql.
--
-- GRAIN
-- enrollments has one row per student, term, course, component and section.
-- A course with a lecture and a lab gives two rows. TUT and LAB rows usually
-- carry 0 credits and no grade. The unique key uses course_id, so a re-export
-- that changes only the spelling updates the existing attempt instead of
-- inserting a second one.
--
-- COURSE CODES
-- course_code references course_codes(code), so it stores the exact code that
-- appears on the transcript (including a program variant such as MATH 211I).
-- course_id is the resolved identity and the attempt key. The views in
-- R002_views.sql group repeat attempts by course_id, so CSC 205 and CSCI 205
-- count as the same course.
--
-- DERIVED VERSUS OFFICIAL FIGURES
-- credits is the attempted credit value. Quality points and credits earned are
-- computed in v_transcript from grade_scale. The nullable columns credits_earned
-- and quality_points on enrollments hold OFFICIAL figures taken from a transcript.
-- When present they override the computed value.
--
-- is_transfer is derived from grade = 'TR' by the trigger at the end of this
-- file, so the flag and the grade cannot disagree. is_in_progress is generated
-- from grade IS NULL: registration rows are kept for the registration view,
-- but readers that mean graded attempts can exclude them explicitly.
--
-- TERMS
-- term_id is the source year plus the term code, for example 2023FALL.
-- academic_year is written as 2023-2024. term_order sorts terms in time:
-- year * 10 plus 1 for FALL, 2 for SPRG, 3 for SUMMER.
--
-- TEST SCORES AND TERM SUMMARIES
-- test_scores holds placement and entrance tests per student. term_summaries holds
-- OFFICIAL per-term figures from a transcript, one row per student and term. The
-- computed equivalent is the v_term_gpa view, so the two can be compared.
--
-- students.curriculum and students.department are taken from the student's latest
-- term in the export. The other student columns are filled from other sources and
-- the loader never overwrites them. Note: linking users (0006_chat_persistence)
-- to students(student_id) is deferred to Task 7.9 (authentication).

CREATE TABLE students (
    student_id      BIGINT PRIMARY KEY,
    full_name       TEXT,
    previous_school TEXT,
    program         TEXT,
    major           TEXT,
    degree_awarded  TEXT,
    curriculum      TEXT,
    department      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE terms (
    term_id       TEXT PRIMARY KEY,
    academic_year TEXT NOT NULL,
    season        TEXT NOT NULL CHECK (season IN ('FALL', 'SPRG', 'SUMMER')),
    term_order    INTEGER NOT NULL UNIQUE
);

CREATE TABLE enrollments (
    enrollment_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    student_id     BIGINT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    term_id        TEXT   NOT NULL REFERENCES terms(term_id),
    course_id      BIGINT NOT NULL REFERENCES courses(course_id),
    course_code    TEXT   NOT NULL REFERENCES course_codes(code),
    sub_type       TEXT   NOT NULL CHECK (sub_type IN ('LECT', 'TUT', 'LAB', 'PRAC', 'PROJ')),
    section        TEXT   NOT NULL,
    curriculum     TEXT,
    department     TEXT,
    credits        NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (credits >= 0),
    grade          TEXT REFERENCES grade_scale(grade),
    is_in_progress BOOLEAN GENERATED ALWAYS AS (grade IS NULL) STORED,
    credits_earned NUMERIC(5,2) CHECK (credits_earned IS NULL OR credits_earned >= 0),
    quality_points NUMERIC(6,2) CHECK (quality_points IS NULL OR quality_points >= 0),
    is_transfer    BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT uq_enrollment_attempt
        UNIQUE (student_id, term_id, course_id, sub_type, section)
);

CREATE INDEX idx_enroll_student ON enrollments(student_id);

CREATE INDEX idx_enroll_student_term ON enrollments(student_id, term_id);

CREATE INDEX idx_enroll_term ON enrollments(term_id);

CREATE INDEX idx_enroll_course ON enrollments(course_code);

CREATE INDEX idx_enroll_course_id ON enrollments(course_id);

-- Eligibility and the degree audit read one student's courses repeatedly.
CREATE INDEX idx_enroll_student_course ON enrollments(student_id, course_id);

-- grade = 'TR' is the single source of truth for transfer credit. The flag is
-- kept in sync for every writer, including direct SQL.
CREATE OR REPLACE FUNCTION sync_enrollment_transfer() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.is_transfer := COALESCE(NEW.grade = 'TR', FALSE);
    RETURN NEW;
END $$;

CREATE TRIGGER trg_enrollment_transfer
BEFORE INSERT OR UPDATE OF grade, is_transfer ON enrollments
FOR EACH ROW EXECUTE FUNCTION sync_enrollment_transfer();

CREATE TABLE test_scores (
    test_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    student_id BIGINT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    test_name  TEXT NOT NULL,
    test_date  DATE,
    score      NUMERIC(5,2) CHECK (score IS NULL OR score >= 0)
);

CREATE INDEX idx_test_scores_student ON test_scores(student_id);

CREATE TABLE term_summaries (
    student_id            BIGINT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    term_id               TEXT   NOT NULL REFERENCES terms(term_id),
    attempted_credits     NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (attempted_credits >= 0),
    earned_credits        NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (earned_credits >= 0),
    total_credits         NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (total_credits >= 0),
    gpa_credits           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (gpa_credits >= 0),
    transfer_credits      NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (transfer_credits >= 0),
    quality_points        NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (quality_points >= 0),
    term_gpa              NUMERIC(4,2) CHECK (term_gpa IS NULL OR term_gpa >= 0),
    cum_attempted_credits NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_attempted_credits >= 0),
    cum_earned_credits    NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_earned_credits >= 0),
    cum_total_credits     NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_total_credits >= 0),
    cum_gpa_credits       NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_gpa_credits >= 0),
    cum_transfer_credits  NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (cum_transfer_credits >= 0),
    cum_quality_points    NUMERIC(8,2) NOT NULL DEFAULT 0 CHECK (cum_quality_points >= 0),
    cum_gpa               NUMERIC(4,2) CHECK (cum_gpa IS NULL OR cum_gpa >= 0),
    PRIMARY KEY (student_id, term_id)
);
