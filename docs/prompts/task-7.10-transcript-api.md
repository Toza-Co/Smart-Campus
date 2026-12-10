# Task 7.10 — Transcript API (issue #106)

You are working in the Smart Campus repo (FastAPI backend, PostgreSQL 16).
Implement `GET /api/v1/students/me/transcript` on top of the existing views `v_transcript` and `v_term_gpa`.

## Hard rules
- Branch from the **Back-end track branch** (not `test`, not `main`): `feature/transcript-api`.
- Open a PR into the Back-end track branch with `Refs #106`. **Never merge. Never push to `test`, `main` or a track branch.**
- Do not commit secrets, `.env`, model files, caches, or the doctor's spreadsheet.
- Do not log full student IDs (mask all but the last 3 digits).
- Do not invent results. If something could not be run or checked, write "not verified".
- Work in phases. Stop after Phase A and wait for my approval.

## Context you must respect
- GPA logic lives in the views (`backend/scripts/repeatable/R002_views.sql`). **Do not recompute GPA, credits, repeat replacement or transfer handling in Python.** Read the view columns.
- Identity: use the existing `get_current_student_id` dependency (`backend/app/api/deps/identity.py`). Same 401 behaviour as the dashboard. Do not echo the student ID in any response.
- Put the route next to the dashboard under the `/students/me` prefix (new file `transcript.py` or the dashboard router, your call; say which and why).
- Student IDs are 9-digit text and may start with "0". The DB column is `bigint`; convert only inside the repository, as `DashboardRepository` does.
- The sheet's term labels are `FALL`, `SPRG`, `SUMMER`. Check how `terms` stores them and that ordering uses `terms.term_order`, never string sorting.

## Decisions already made (do not reopen)
1. **Every attempt is listed**, including repeated and replaced ones. Replaced attempts are flagged, and the GPA ignores them (the view already does this).
2. **Rows mirror the spreadsheet**: one row per enrollment component (LECT/LAB/TUT/PRAC/PROJ), grouped by term. No grouping of components under a course.
3. **A per-term series is included** (`term_gpa` and `cum_gpa` per term) so the frontend can draw a chart. No extra endpoint.
4. **One credit rule**: a component is "credit-bearing" when `credits > 0`. The dashboard currently counts in-progress credits with `sub_type IN ('LECT','PRAC','PROJ') AND credits > 0`. Make both use the same rule. Prefer one shared SQL fragment or repository function. If this changes dashboard numbers for any demo student, report it and do not hide it.

## Response shape (propose changes in Phase A if the views make something awkward)
```
{
  "curriculum": str | null,
  "data_as_of": datetime,
  "summary": {
    "cum_gpa": number | null,
    "earned_credits": number,
    "transfer_credits": number,
    "in_progress_credits": number
  },
  "terms": [                       // chronological, by term_order
    {
      "year": int, "term": "FALL" | "SPRG" | "SUMMER", "term_id": ...,
      "status": "completed" | "in_progress",
      "term_gpa": number | null,   // null for an in-progress term
      "cum_gpa": number | null,
      "attempted_credits": number,
      "earned_credits": number,
      "courses": [
        {
          "course_code": str, "title": str | null,
          "sub_type": "LECT" | "LAB" | "TUT" | "PRAC" | "PROJ",
          "section": str, "credits": number, "grade": str | null,
          "credits_earned": number,
          "counts_for_gpa": bool,
          "is_latest_attempt": bool,   // false = replaced by a later attempt
          "is_transfer": bool,
          "is_in_progress": bool
        }
      ]
    }
  ]
}
```
Rules:
- A term is `in_progress` when its rows are ungraded (grade is NULL). Its credits go to `in_progress_credits` only. They must **not** enter `cum_gpa`, `earned_credits` or `term_gpa`.
- Transfer (`TR`) rows are shown in their own term, count as earned credits, and never affect GPA.
- `W`, `WP`, `I`, `INC` rows are shown but never count in GPA or replace an earlier grade.
- `P` counts as earned credit and not in GPA.
- Zero-credit components are shown with `credits: 0` and never add credits or GPA weight.
- Unknown student ID or malformed ID: the same 401 as the dashboard. A valid student with no enrollments: 200 with empty `terms`, null GPA and zeros.
- Use Pydantic response models in `app/schemas/`. Numbers from `numeric` columns must serialise consistently with the dashboard (check how it handles `Decimal`).

## Phase A — inspect, then STOP
1. Read: `R002_views.sql`, `dashboard_repository.py`, `dashboard_service.py`, `schemas/dashboard.py`, `api/v1/dashboard.py`, `docs/dashboard_api.md`, `docs/schema.md`, `backend/tests/test_student_views.py`, `backend/app/seeds/demo_data.py`, `docs/demo_data.md`.
2. Report:
   - which view columns map to each response field, and any field that has no view column;
   - how the current (in-progress) term is detected, and what `v_term_gpa` returns for a term with only ungraded rows (check `cum_gpa`, `earned`, `attempted`);
   - whether `attempted` in `v_term_gpa` includes in-progress credits (I think it does; confirm), and what you will report for an in-progress term;
   - the dashboard vs transcript credit-rule difference and your fix;
   - how demo data is loaded today (seed file vs the spreadsheet loader from task 2.13), and whether the demo students below exist in the dev DB.
3. Propose the file list and the test list. **Wait for my approval.**

## Phase B — implement
- Repository with one query per concern (student row, term rows, course rows). No N+1 queries.
- Service that assembles the response. Router. Schemas.
- Fix the dashboard credit rule to match (Decision 4), with a test.
- Docs: new `docs/transcript_api.md` (shape, rules, examples, the demo students) and update `docs/dashboard_api.md` if the credit rule changed. Link it from the README or docs index if one exists.
- Update `docs/demo_data.md` if you add seed rows.

## Phase C — tests
Use the existing test style and DB fixtures (`test_student_views.py` shows how). Required cases:
1. **Repeats**: both attempts listed, the replaced one has `is_latest_attempt=false` and `counts_for_gpa=false`, GPA uses only the latest.
2. **Component-only retake**: a lab retaken alone replaces only the lab.
3. **Zero-credit components**: shown, no credits, no GPA weight, and a zero-credit pass does not complete a failed course.
4. **In-progress term**: `status="in_progress"`, `term_gpa=null`, credits only in `in_progress_credits`, `cum_gpa` unchanged by it.
5. **Transfer rows**: earned credits yes, GPA no, attempted no.
6. **W / WP / I** rows do not replace an earlier grade.
7. **Empty student**: 200 with an empty `terms` list.
8. **Unknown ID, malformed ID, missing header**: the same 401 as the dashboard.
9. **Leading-zero IDs** (for example `000000101`) round-trip correctly.
10. **Consistency**: for every demo student, `summary.cum_gpa`, `earned_credits` and `in_progress_credits` equal the dashboard's values.
11. **Hand-calculated GPA**: see below.
12. Term order is chronological across `SPRG`, `SUMMER`, `FALL` (not alphabetical).
13. No full student ID appears in logs.

## Hand-calculated GPA for the demo students
The acceptance criterion says the GPA must match hand-calculated values. I produced the candidates below from the doctor's spreadsheet with an independent script (grade scale from `R001_grade_scale.sql`, the latest GPA-counting attempt per course code and component, W/WP/I/P/TR excluded). The expected values are **provisional**: the script normalizes course codes by stripping punctuation only, so it may differ from the course registry for code variants (for example `CSC 205` vs `CSCI 205`).

| Case | Student ID | Provisional cum GPA | GPA credits |
|---|---|---|---|
| Repeats | 061380746 | 0.47 | 21 |
| Repeats + transfer | 249817734 | 0.00 | 12 |
| Repeats + zero-credit graded row | 331714152 | 0.00 | 9 |
| Zero-credit graded rows | 252548261 | 2.82 | 62 |
| Transfer rows | 679615069 | 2.57 | 114 |
| In-progress term | 955010559 | 2.37 | 65 |
| Withdrawals | 774090950 | 2.20 | 24 |
| Everything mixed | 816580415 | 0.41 | 20 |

What to do with them:
1. For each student, build the expected value **from the spreadsheet rows yourself** (a small script outside the app code, or by hand for the two smallest students) and compare it with the provisional value above and with the API.
2. Any mismatch is a finding. Report it with the rows that cause it. Do **not** change a view or an expected value to make a test pass.
3. Two students must be calculated fully by hand in the PR description (course by course): one with a repeat and one with a transfer row.
4. Store the final expected values in a test fixture file with a comment saying where each came from.
5. These IDs come from anonymized data. Do not copy any other spreadsheet rows into the repo. Seed only what the tests need, or load from a local path that is gitignored. If the spreadsheet is not available in the test environment, those tests must **skip with a clear reason** and not pass silently.

## Final report (required)
- Files changed, tests added, test results (the real output), and anything "not verified".
- Every mismatch between the views, the API and the hand calculation.
- Any change to dashboard numbers.
- Open questions for me.
