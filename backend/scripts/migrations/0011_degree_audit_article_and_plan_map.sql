-- =============================================================================
-- Smart Campus - degree audit: requirement articles and student plan mapping
--
-- 1. degree_requirements.article
--    The bylaws article a requirement comes from, as written in the source
--    heading ("مادة (36)" -> '36'). Filled by the plan loader
--    (app.ingestion.load_academic_plan); NULL when the source has no article
--    heading before the requirement table. Never guessed.
--
-- 2. student_plan_map
--    Maps a student's free-text program and major (students.program,
--    students.major) to a degree plan, for GET /api/v1/students/me/degree-audit.
--    Keys are normalised: lower case, trimmed, inner whitespace collapsed to one
--    space. major_text = '' matches any major of that program. Lookup tries the
--    exact (program, major) row first, then (program, ''). No match, or a
--    mapped plan that is not loaded, means "plan not available".
--    program_code / track / catalog_year are plain text (no foreign key) so the
--    map can exist before the plans are loaded; catalog_year NULL = newest.
--
--    Computer Science has four track plans. A CS student whose major names a
--    track gets that track's plan. Any other CS student (no major, or a major
--    that names no track) defaults to CS 'general': the shared core that every
--    track requires, written by the plan loader with --core-plan general. The
--    track is never guessed; the audit warns that track courses are not
--    included.
--
-- Numbered 0011 because the Teams Q&A work adds 0010_knowledge_source_type.sql;
-- the runner refuses a new file that sorts before an applied one.
-- =============================================================================

ALTER TABLE degree_requirements ADD COLUMN IF NOT EXISTS article TEXT;

COMMENT ON COLUMN degree_requirements.article IS
    'Bylaws article number the requirement comes from (from the source heading); NULL if the source has none';

CREATE TABLE IF NOT EXISTS student_plan_map (
    program_text TEXT NOT NULL CHECK (program_text <> ''),
    major_text   TEXT NOT NULL DEFAULT '',
    program_code TEXT NOT NULL,
    track        TEXT NOT NULL DEFAULT 'general',
    catalog_year TEXT,
    note         TEXT,
    PRIMARY KEY (program_text, major_text),
    CHECK (program_text = lower(btrim(regexp_replace(program_text, '\s+', ' ', 'g')))),
    CHECK (major_text = lower(btrim(regexp_replace(major_text, '\s+', ' ', 'g'))))
);

COMMENT ON TABLE student_plan_map IS
    'Student program/major text -> degree plan (program code, track, catalog year) for the degree audit';

INSERT INTO student_plan_map (program_text, major_text, program_code, track, note) VALUES
    ('artificial intelligence', '', 'AI',   'general', 'single plan'),
    ('biomedical informatics',  '', 'BMD',  'general', 'single plan'),
    ('cybersecurity',           '', 'CSEC', 'general', 'single plan'),
    ('computer science', '', 'CS', 'general', 'no track recorded: shared core only'),
    ('computer science', 'data engineering',     'CS', 'data_engineering',     'CS track'),
    ('computer science', 'media informatics',    'CS', 'media_informatics',    'CS track'),
    ('computer science', 'software engineering', 'CS', 'software_engineering', 'CS track'),
    ('computer science', 'quantum computing',    'CS', 'quantum_computing',    'CS track')
ON CONFLICT (program_text, major_text) DO NOTHING;
