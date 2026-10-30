-- 0002_academic_core: catalog, prerequisite rules, degree requirements
--
-- OVERVIEW
-- Creates the academic data model. app.ingestion.load_academic writes it from
-- the bylaws markdown and app.services.eligibility reads the prerequisite part.
-- The model has three layers:
--   1. Catalog:        grade_scale, courses
--   2. Prerequisites:  prerequisite_groups, course_prerequisites
--   3. Degree rules:   programs, degree_plans, degree_requirements,
--                      degree_requirement_courses, degree_requirement_patterns
--
-- HOW IT RUNS
-- store.apply_migration executes every file in scripts/migrations in name order,
-- every time the loader or the tests start. There is no applied-migrations table,
-- so every statement must be idempotent (IF NOT EXISTS). The script is split on
-- every semicolon, so keep semicolons out of comments and string literals.
--
-- RELATIONSHIPS
--   programs 1--n degree_plans 1--n degree_requirements
--       degree_requirements 1--n degree_requirement_courses --n--1 courses
--       degree_requirements 1--n degree_requirement_patterns
--   courses 1--n prerequisite_groups 1--n course_prerequisites --n--1 courses
--
-- TABLE GUIDE
--   grade_scale                  grade letter to quality points. Used by
--                                min_grade checks and GPA. quality_points is NULL
--                                for ungraded results such as P
--   courses                      one row per course code. load_academic also adds
--                                stub rows for prerequisite codes missing from the
--                                catalog (policy --missing stub)
--   prerequisite_groups          one row per AND-group of a course. Child edges are
--                                the OR alternatives of that group
--   course_prerequisites         one edge: group_id requires requires_course_code.
--                                type is prerequisite or corequisite (completed OR
--                                taken in the same term). min_grade is optional
--   programs                     degree programs, for example CS
--   degree_plans                 one plan per program, track and catalog year.
--                                total_credits is the sum of top-level requirements
--   degree_requirements          one rule inside a plan, see rule_type below
--   degree_requirement_courses   the courses a requirement lists
--   degree_requirement_patterns  subject prefix and level range for any_course rules
--
-- DELETE BEHAVIOUR
-- Deleting a course removes its prerequisite groups and edges. Deleting a program
-- removes its plans, and deleting a plan removes its requirements, course lists
-- and patterns. This is what lets load_academic replace a plan by deleting it and
-- inserting it again inside one transaction. An edge cannot point at a course that
-- is not in courses, and a course cannot require itself.
--
-- PREREQUISITE RULE SHAPE (conjunctive normal form)
--   every group of a course must be satisfied  (AND between groups)
--   inside one group, any single edge is enough (OR between edges)
--   Example: A and (B or C) is two groups, [A] and [B, C].
--
-- rule_type semantics
--   all_of          every listed course is required
--   choose_credits  earn min_credits from the listed courses
--   choose_n        pass choose_n of the listed courses
--   any_course      earn min_credits from courses matching the patterns
--                   (no patterns at all means any catalog course, i.e. free electives)
--
-- category values: university, faculty, core, elective, free, other.
-- Constraints reject a max below the min, a choose_n rule without choose_n, and a
-- choose_n value on any other rule.

-- ---------------------------------------------------------------------------
-- Catalog (ported from the SQLite schema.sql)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS grade_scale (
    grade          TEXT PRIMARY KEY,
    quality_points NUMERIC(4,2),
    counts_in_gpa  BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS courses (
    course_code     TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    sub_type        TEXT CHECK (sub_type IN ('Lecture', 'Tutorial')),
    default_credits NUMERIC(5,2) NOT NULL DEFAULT 3.00 CHECK (default_credits >= 0)
);

-- ---------------------------------------------------------------------------
-- Prerequisite rules: AND of OR groups (conjunctive normal form)
--   * every group of a course must be satisfied (AND between groups)
--   * inside one group, any single edge is enough (OR between edges)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS prerequisite_groups (
    group_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    course_code TEXT NOT NULL REFERENCES courses(course_code) ON DELETE CASCADE,
    note        TEXT,
    source_file TEXT,
    source_page INTEGER,
    UNIQUE (group_id, course_code)
);

CREATE TABLE IF NOT EXISTS course_prerequisites (
    group_id             BIGINT NOT NULL,
    course_code          TEXT   NOT NULL,
    requires_course_code TEXT   NOT NULL REFERENCES courses(course_code),
    type                 TEXT   NOT NULL CHECK (type IN ('prerequisite', 'corequisite')),
    min_grade            TEXT   REFERENCES grade_scale(grade),
    PRIMARY KEY (group_id, requires_course_code),
    FOREIGN KEY (group_id, course_code)
        REFERENCES prerequisite_groups (group_id, course_code) ON DELETE CASCADE,
    CHECK (course_code <> requires_course_code)
);

CREATE INDEX IF NOT EXISTS idx_prereq_groups_course ON prerequisite_groups(course_code);

CREATE INDEX IF NOT EXISTS idx_prereq_requires ON course_prerequisites(requires_course_code);

-- ---------------------------------------------------------------------------
-- Programs, plans and degree requirements
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS programs (
    program_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL
);

-- One plan per program, track and catalog year (bylaws change by cohort)
CREATE TABLE IF NOT EXISTS degree_plans (
    plan_id       INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    program_id    INTEGER NOT NULL REFERENCES programs(program_id) ON DELETE CASCADE,
    track         TEXT NOT NULL DEFAULT 'general',
    catalog_year  TEXT NOT NULL,
    total_credits NUMERIC(6,2) NOT NULL CHECK (total_credits > 0),
    source_file   TEXT,
    UNIQUE (program_id, track, catalog_year)
);


CREATE TABLE IF NOT EXISTS degree_requirements (
    requirement_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_id        INTEGER NOT NULL REFERENCES degree_plans(plan_id) ON DELETE CASCADE,
    category       TEXT NOT NULL
        CHECK (category IN ('university', 'faculty', 'core', 'elective', 'free', 'other')),
    name           TEXT NOT NULL,
    rule_type      TEXT NOT NULL
        CHECK (rule_type IN ('all_of', 'choose_credits', 'choose_n', 'any_course')),
    min_credits    NUMERIC(5,2) NOT NULL CHECK (min_credits >= 0),
    max_credits    NUMERIC(5,2),
    choose_n       INTEGER,
    note           TEXT,
    source_file    TEXT,
    source_page    INTEGER,
    CHECK (max_credits IS NULL OR max_credits >= min_credits),
    CHECK (rule_type <> 'choose_n' OR (choose_n IS NOT NULL AND choose_n >= 1)),
    CHECK (rule_type = 'choose_n' OR choose_n IS NULL)
);

CREATE INDEX IF NOT EXISTS idx_degree_req_plan ON degree_requirements(plan_id);

CREATE TABLE IF NOT EXISTS degree_requirement_courses (
    requirement_id INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE,
    course_code    TEXT    NOT NULL REFERENCES courses(course_code),
    PRIMARY KEY (requirement_id, course_code)
);

-- Pattern rows cover "any CSCI course at 400 level" and the XXXX XXX placeholders
CREATE TABLE IF NOT EXISTS degree_requirement_patterns (
    pattern_id     INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE,
    subject_prefix TEXT,
    min_level      INTEGER,
    max_level      INTEGER,
    CHECK (min_level IS NULL OR max_level IS NULL OR max_level >= min_level)
);

CREATE INDEX IF NOT EXISTS idx_degree_req_patterns ON degree_requirement_patterns(requirement_id);