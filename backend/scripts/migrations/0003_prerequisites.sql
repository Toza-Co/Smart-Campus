-- 0003_prerequisites: prerequisite rules and prerequisite conditions
--
-- OVERVIEW
-- app.ingestion.load_academic_plan writes these tables from the bylaws markdown
-- and app.services.prereq_eligibility reads the course edges.
--
-- PREREQUISITE RULE SHAPE (conjunctive normal form)
--   every group of a course must be satisfied  (AND between groups)
--   inside one group, any single edge is enough (OR between edges)
--   Example: A and (B or C) is two groups, [A] and [B, C].
--
-- COURSE IDENTIFIERS
-- Rules point at courses(course_id), never at a spelling of a code. A student who
-- completed CSCI 205 therefore satisfies a prerequisite written as CSC 205: both
-- codes resolve to the same course_id.
--
-- TABLE GUIDE
--   prerequisite_groups            one row per AND-group of a course. Child edges
--                                  are the OR alternatives of that group
--   course_prerequisites           one edge: group_id requires requires_course_id.
--                                  type is prerequisite or corequisite (completed OR
--                                  taken in the same term). min_grade is optional
--   course_prerequisite_conditions one row per course for conditions that are not
--                                  course edges: class standing (Junior), completed
--                                  credit hours (87), and non-course alternatives
--                                  such as a high school certificate. They cannot be
--                                  stored as edges. prereq_eligibility.py does not
--                                  enforce them yet, a future check should read this
--                                  table. load_academic_plan rewrites the row on every
--                                  run and deletes it when the cell has no condition
--
-- DELETE BEHAVIOUR
-- Deleting a course removes its groups and edges. An edge cannot point at a course
-- that is not in courses, a course cannot require itself, and an edge must belong
-- to a group of the same course (composite foreign key).

CREATE TABLE prerequisite_groups (
    group_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    course_id   BIGINT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    note        TEXT,
    source_file TEXT,
    source_page INTEGER,
    UNIQUE (group_id, course_id)
);

CREATE TABLE course_prerequisites (
    group_id           BIGINT NOT NULL,
    course_id          BIGINT NOT NULL,
    requires_course_id BIGINT NOT NULL REFERENCES courses(course_id),
    type               TEXT   NOT NULL CHECK (type IN ('prerequisite', 'corequisite')),
    min_grade          TEXT   REFERENCES grade_scale(grade),
    PRIMARY KEY (group_id, requires_course_id),
    FOREIGN KEY (group_id, course_id)
        REFERENCES prerequisite_groups (group_id, course_id) ON DELETE CASCADE,
    CHECK (course_id <> requires_course_id)
);

CREATE INDEX idx_prereq_groups_course ON prerequisite_groups(course_id);

CREATE INDEX idx_prereq_requires ON course_prerequisites(requires_course_id);

CREATE TABLE course_prerequisite_conditions (
    course_id              BIGINT PRIMARY KEY REFERENCES courses(course_id) ON DELETE CASCADE,
    min_standing           TEXT CHECK (min_standing IN ('Freshman', 'Sophomore', 'Junior', 'Senior')),
    min_credits            INTEGER CHECK (min_credits IS NULL OR min_credits >= 0),
    non_course_alternative TEXT,
    non_course_text        TEXT,
    raw_text               TEXT,
    source_file            TEXT,
    source_page            INTEGER
);
