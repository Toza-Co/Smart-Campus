-- 0003_prereq_conditions: conditions, nested requirement pools, placement gating
--
-- OVERVIEW
-- Extends the 0002 model with three things the bylaws need. It must run after
-- 0002 because it adds a table and columns that reference 0002 tables. Every
-- statement is idempotent, and semicolons must stay out of comments and string
-- literals because store._split_statements splits on every semicolon.
--
-- 1. course_prerequisite_conditions (new table, one row per course)
--    The prerequisite parser also extracts conditions that are not course edges:
--    class standing (Junior), completed credit hours (87), and non-course
--    alternatives such as a high school certificate or permission. They cannot be
--    stored as edges, so they live here. eligibility.py does not enforce them
--    yet. A future check should read this table.
--      min_standing            Freshman, Sophomore, Junior or Senior
--      min_credits             completed credit hours needed
--      non_course_alternative  "or equivalent" style alternative to the course edges
--      non_course_text         whole cell when it contains no course code
--      raw_text                original cell text for auditing
--      source_file/page        where the cell came from
--
-- 2. degree_requirements.parent_requirement_id (new column)
--    Requirement pools can nest: a Select 15 parent with Pool 1 (6 credits) and
--    Pool 2 (9 credits) children. Children point at their parent. Only top-level
--    requirements (parent_requirement_id IS NULL) count toward a plan total.
--    Deleting a parent deletes its children.
--
-- 3. degree_requirement_courses.placement_gated (new column)
--    Zero-credit courses (placement or remedial) stay in their requirement but
--    are flagged, so a degree audit does not silently drop or force them.
--
-- load_academic fills all three. It rewrites the conditions row for a course on
-- every run, and deletes the row when the cell no longer has any condition.
CREATE TABLE IF NOT EXISTS course_prerequisite_conditions (
    course_code            TEXT PRIMARY KEY REFERENCES courses(course_code) ON DELETE CASCADE,
    min_standing           TEXT CHECK (min_standing IN ('Freshman', 'Sophomore', 'Junior', 'Senior')),
    min_credits            INTEGER CHECK (min_credits IS NULL OR min_credits >= 0),
    non_course_alternative TEXT,
    non_course_text        TEXT,
    raw_text               TEXT,
    source_file            TEXT,
    source_page            INTEGER
);

ALTER TABLE degree_requirements
    ADD COLUMN IF NOT EXISTS parent_requirement_id INTEGER
    REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_degree_req_parent ON degree_requirements(parent_requirement_id);

ALTER TABLE degree_requirement_courses
    ADD COLUMN IF NOT EXISTS placement_gated BOOLEAN NOT NULL DEFAULT FALSE;