-- R001_grade_scale: seed the grade policy (repeatable, runs on every start)
--
-- The values below are a STANDARD 4.0 SCALE PLACEHOLDER. Check them against the
-- bylaws and fix them with UPDATE statements. This script only inserts grades that
-- are missing and only fills is_passing where it is still NULL, so your corrections
-- survive every start.
 
INSERT INTO grade_scale (grade, quality_points, counts_in_gpa, is_passing) VALUES
    ('A+',  4.00, TRUE,  TRUE),
    ('A',   4.00, TRUE,  TRUE),
    ('A-',  3.70, TRUE,  TRUE),
    ('B+',  3.30, TRUE,  TRUE),
    ('B',   3.00, TRUE,  TRUE),
    ('B-',  2.70, TRUE,  TRUE),
    ('C+',  2.30, TRUE,  TRUE),
    ('C',   2.00, TRUE,  TRUE),
    ('C-',  1.70, TRUE,  TRUE),
    ('D+',  1.30, TRUE,  TRUE),
    ('D',   1.00, TRUE,  TRUE),
    ('F',   0.00, TRUE,  FALSE),
    ('WF',  0.00, TRUE,  FALSE),
    ('P',   NULL, FALSE, TRUE),
    ('TR',  NULL, FALSE, TRUE),
    ('W',   NULL, FALSE, FALSE),
    ('WP',  NULL, FALSE, FALSE),
    ('I',   NULL, FALSE, FALSE),
    ('INC', NULL, FALSE, FALSE)
ON CONFLICT (grade) DO UPDATE
    SET is_passing = COALESCE(grade_scale.is_passing, EXCLUDED.is_passing);
 