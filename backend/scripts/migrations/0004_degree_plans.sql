-- 0004_degree_plans: programs, degree plans and degree requirements
--
-- OVERVIEW
-- app.ingestion.load_academic_plan replaces a plan by deleting it and inserting it
-- again inside one transaction, which works because deleting a program removes its
-- plans, and deleting a plan removes its requirements, course lists and patterns.
--
-- RELATIONSHIPS
--   programs 1--n degree_plans 1--n degree_requirements
--       degree_requirements 1--n degree_requirement_courses --n--1 courses
--       degree_requirements 1--n degree_requirement_patterns
--       degree_requirements 1--n degree_requirements (nested pools, via parent)
--
-- TABLE GUIDE
--   programs                     degree programs, for example CS
--   degree_plans                 one plan per program, track and catalog year.
--                                total_credits is the sum of top-level requirements
--   degree_requirements          one rule inside a plan, see rule_type below.
--                                Requirement pools can nest: a Select 15 parent with
--                                Pool 1 (6 credits) and Pool 2 (9 credits) children.
--                                Children point at their parent through
--                                parent_requirement_id, only top-level requirements
--                                count toward the plan total, and deleting a parent
--                                deletes its children
--   degree_requirement_courses   the courses a requirement lists. placement_gated
--                                marks zero-credit placement or remedial courses so a
--                                degree audit does not silently drop or force them
--   degree_requirement_patterns  subject prefix and level range for any_course rules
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
 
CREATE TABLE programs (
    program_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL
);
 
CREATE TABLE degree_plans (
    plan_id       INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    program_id    INTEGER NOT NULL REFERENCES programs(program_id) ON DELETE CASCADE,
    track         TEXT NOT NULL DEFAULT 'general',
    catalog_year  TEXT NOT NULL,
    total_credits NUMERIC(6,2) NOT NULL CHECK (total_credits > 0),
    source_file   TEXT,
    UNIQUE (program_id, track, catalog_year)
);
 
CREATE TABLE degree_requirements (
    requirement_id        INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_id               INTEGER NOT NULL REFERENCES degree_plans(plan_id) ON DELETE CASCADE,
    category              TEXT NOT NULL
        CHECK (category IN ('university', 'faculty', 'core', 'elective', 'free', 'other')),
    name                  TEXT NOT NULL,
    rule_type             TEXT NOT NULL
        CHECK (rule_type IN ('all_of', 'choose_credits', 'choose_n', 'any_course')),
    min_credits           NUMERIC(5,2) NOT NULL CHECK (min_credits >= 0),
    max_credits           NUMERIC(5,2),
    choose_n              INTEGER,
    note                  TEXT,
    source_file           TEXT,
    source_page           INTEGER,
    parent_requirement_id INTEGER REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE,
    CHECK (max_credits IS NULL OR max_credits >= min_credits),
    CHECK (rule_type <> 'choose_n' OR (choose_n IS NOT NULL AND choose_n >= 1)),
    CHECK (rule_type = 'choose_n' OR choose_n IS NULL)
);
 
CREATE INDEX idx_degree_req_plan ON degree_requirements(plan_id);
 
CREATE INDEX idx_degree_req_parent ON degree_requirements(parent_requirement_id);
 
CREATE TABLE degree_requirement_courses (
    requirement_id  INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE,
    course_id       BIGINT  NOT NULL REFERENCES courses(course_id),
    placement_gated BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (requirement_id, course_id)
);

CREATE INDEX idx_degree_req_course_course
    ON degree_requirement_courses(course_id);
 
CREATE TABLE degree_requirement_patterns (
    pattern_id     INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE,
    subject_prefix TEXT,
    min_level      INTEGER,
    max_level      INTEGER,
    CHECK (min_level IS NULL OR max_level IS NULL OR max_level >= min_level)
);
 
CREATE INDEX idx_degree_req_patterns ON degree_requirement_patterns(requirement_id);
 