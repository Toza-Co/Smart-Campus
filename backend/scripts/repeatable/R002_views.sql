-- R002_views: transcript and GPA views (repeatable, runs on every start)
--
-- Views are dropped and recreated each start, so changing one is just editing this
-- file. They depend on the tables from migrations 0002 and 0005. A later migration
-- that drops, renames or retypes a column these views use must start with
-- DROP VIEW IF EXISTS for them, and this file recreates them afterwards.
--
-- v_transcript         one row per enrollment with quality points and credits earned.
--                      Official values stored on enrollments win over computed ones.
--                      Every attempt is kept, see REPEATED COURSES below
-- v_term_gpa           per student and term GPA, transfer credits and cumulative
--                      figures. Attempted credits exclude transfer rows; transfer
--                      credit is reported separately and still counts as earned.
-- v_completed_courses  one row per student and course the student has passed, with the
--                      best grade and the course-level credit total (the largest
--                      passing credit value of each component type in that term).
--                      Any passing component counts, so a tutorial/lab-only course
--                      is not lost. Feed it to prereq_eligibility.is_eligible as
--                      completed.
--
-- COURSE VERSUS COURSE CODE
-- Enrollments keep the code the student registered under and the course_id it
-- resolved to at load time. The views use that stored course_id, so repeat
-- attempts and prerequisites use the course, not a spelling: CSC 205 and
-- CSCI 205 are one course, and MATH 211I is the AI-program code for MATH 211.
-- Storing the id also keeps historical identity stable if a code is later moved
-- to another course.
--
-- REPEATED COURSES
-- Every attempt stays in enrollments. For the GPA only the LATEST attempt of a course
-- counts. An attempt is a row whose grade counts in the GPA (A+ to F and WF).
-- W, WP, I, INC, P, TR and rows without a grade never replace an earlier attempt, so
-- withdrawing from a retake leaves the earlier grade in place. Components taken in
-- the same term (lecture and lab) belong to the same attempt.
--   superseded_at   term_order of the next GPA-counting attempt of the same course,
--                   NULL when the row is the latest. Attempts are ordered by
--                   (term_order, enrollment_id), so two sections of one course in
--                   the SAME term also replace each other in cumulative figures.
--   is_latest_attempt, counts_for_gpa   the final state, for ad hoc queries
-- v_term_gpa keeps each term as it was at the time, but it also applies the same
-- within-term replacement: only the latest of two same-term attempts counts.
-- The cumulative columns apply the replacement as of that term, so a replaced
-- grade drops out of the cumulative figures from the term of the retake onward.
-- Cumulative attempted credits count every non-transfer attempt. Cumulative earned
-- credits and transfer credits count a replaced attempt only until it is replaced.

DROP VIEW IF EXISTS v_completed_courses;

DROP VIEW IF EXISTS v_term_gpa;

DROP VIEW IF EXISTS v_transcript;

CREATE VIEW v_transcript AS
WITH base AS (
    SELECT
        e.enrollment_id,
        e.student_id,
        t.term_id,
        t.academic_year,
        t.season,
        t.term_order,
        e.course_id,
        e.course_code,
        c.title AS course_title,
        e.sub_type,
        e.section,
        e.grade,
        e.credits,
        e.is_in_progress,
        gs.quality_points AS grade_points,
        COALESCE(gs.counts_in_gpa, FALSE) AS counts_in_gpa,
        COALESCE(gs.is_passing, FALSE) AS is_passing,
        COALESCE(
            e.quality_points,
            CASE WHEN COALESCE(gs.counts_in_gpa, FALSE)
                 THEN e.credits * COALESCE(gs.quality_points, 0)
                 ELSE 0 END
        ) AS quality_points,
        COALESCE(
            e.credits_earned,
            CASE WHEN COALESCE(gs.is_passing, FALSE) THEN e.credits ELSE 0 END
        ) AS credits_earned,
        (e.is_transfer OR COALESCE(e.grade, '') = 'TR') AS is_transfer,
        MIN(CASE WHEN COALESCE(gs.counts_in_gpa, FALSE) THEN t.term_order END)
            OVER (PARTITION BY e.student_id, e.course_id
                  ORDER BY t.term_order, e.enrollment_id
                  ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS superseded_at
    FROM enrollments e
    JOIN terms t ON t.term_id = e.term_id
    JOIN courses c ON c.course_id = e.course_id
    LEFT JOIN grade_scale gs ON gs.grade = e.grade
)
SELECT
    base.*,
    (superseded_at IS NULL) AS is_latest_attempt,
    (counts_in_gpa AND superseded_at IS NULL) AS counts_for_gpa
FROM base;

CREATE VIEW v_term_gpa AS
WITH term_stats AS (
    SELECT
        student_id,
        term_id,
        term_order,
        SUM(CASE WHEN is_transfer THEN 0 ELSE credits END) AS attempted,
        SUM(CASE WHEN superseded_at IS NULL OR superseded_at > term_order
                 THEN credits_earned ELSE 0 END) AS earned,
        SUM(CASE WHEN (superseded_at IS NULL OR superseded_at > term_order)
                   AND counts_in_gpa
                 THEN credits ELSE 0 END) AS gpa_credits,
        SUM(CASE WHEN (superseded_at IS NULL OR superseded_at > term_order)
                   AND counts_in_gpa
                 THEN quality_points ELSE 0 END) AS qp,
        SUM(CASE WHEN is_transfer
                   AND (superseded_at IS NULL OR superseded_at > term_order)
                 THEN credits_earned ELSE 0 END) AS transfer
    FROM v_transcript
    GROUP BY student_id, term_id, term_order
),
cumulative AS (
    SELECT
        s.student_id,
        s.term_id,
        SUM(CASE WHEN r.is_transfer THEN 0 ELSE r.credits END) AS cum_attempted,
        SUM(CASE WHEN r.superseded_at IS NULL OR r.superseded_at > s.term_order
                 THEN r.credits_earned ELSE 0 END) AS cum_earned,
        SUM(CASE WHEN r.counts_in_gpa AND (r.superseded_at IS NULL OR r.superseded_at > s.term_order)
                 THEN r.credits ELSE 0 END) AS cum_gpa_credits,
        SUM(CASE WHEN r.counts_in_gpa AND (r.superseded_at IS NULL OR r.superseded_at > s.term_order)
                 THEN r.quality_points ELSE 0 END) AS cum_qp,
        SUM(CASE WHEN r.is_transfer AND (r.superseded_at IS NULL OR r.superseded_at > s.term_order)
                 THEN r.credits_earned ELSE 0 END) AS cum_transfer
    FROM term_stats s
    JOIN v_transcript r
      ON r.student_id = s.student_id AND r.term_order <= s.term_order
    GROUP BY s.student_id, s.term_id
)
SELECT
    s.student_id,
    s.term_id,
    s.attempted,
    s.earned,
    s.gpa_credits,
    s.qp,
    s.transfer,
    CASE WHEN s.gpa_credits > 0 THEN ROUND((s.qp / s.gpa_credits)::numeric, 2) END AS term_gpa,
    c.cum_attempted,
    c.cum_earned,
    c.cum_gpa_credits,
    c.cum_qp,
    c.cum_transfer,
    CASE WHEN c.cum_gpa_credits > 0 THEN ROUND((c.cum_qp / c.cum_gpa_credits)::numeric, 2) END AS cum_gpa
FROM term_stats s
JOIN cumulative c ON c.student_id = s.student_id AND c.term_id = s.term_id;

CREATE VIEW v_completed_courses AS
WITH passed AS (
    SELECT * FROM v_transcript WHERE is_passing
),
chosen AS (
    SELECT DISTINCT ON (student_id, course_id)
        student_id,
        course_id,
        course_code,
        grade,
        grade_points,
        term_id,
        term_order,
        enrollment_id
    FROM passed
    ORDER BY student_id, course_id, grade_points DESC NULLS LAST,
             term_order DESC, enrollment_id DESC
),
course_total AS (
    -- Components of one course in one term (lecture, lab, tutorial) share an
    -- attempt. Sum the largest passing credit value of each component type so a
    -- LECT 3 + LAB 1 course totals 4, while two sections of the same lecture in
    -- one term (a same-term retake) still total 3, not 6.
    SELECT student_id, course_id, term_id, SUM(component_credits) AS course_credits
    FROM (
        SELECT student_id, course_id, term_id, sub_type,
               MAX(credits) AS component_credits
        FROM passed
        GROUP BY student_id, course_id, term_id, sub_type
    ) per_component
    GROUP BY student_id, course_id, term_id
)
SELECT
    c.student_id,
    c.course_id,
    c.course_code,
    c.grade,
    c.grade_points,
    c.term_id,
    COALESCE(t.course_credits, 0) AS course_credits
FROM chosen c
LEFT JOIN course_total t
  ON t.student_id = c.student_id
 AND t.course_id = c.course_id
 AND t.term_id = c.term_id;
