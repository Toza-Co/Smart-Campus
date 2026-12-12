# Transcript API (Task 7.10)

`GET /api/v1/students/me/transcript` returns the authenticated student's full
transcript: every attempt, grouped by term in chronological order, with a
per-term GPA series and a cumulative summary.

- **Identity:** taken only from `get_current_student_id()` (see
  [dashboard_api.md](dashboard_api.md#1-student-identity--authentication-stand-in-appapidepsidentitypy)).
  The student ID is never echoed in the response, and logs show only the last
  3 digits.
- **Source of truth:** the views `v_transcript` and `v_term_gpa`
  (`backend/scripts/repeatable/R002_views.sql`). The endpoint does no GPA,
  credit, repeat-replacement or transfer arithmetic of its own.
- **Code:** `app/api/v1/student_transcript.py` (route),
  `app/services/transcript_service.py`, `app/db/transcript_repository.py`,
  `app/schemas/transcript.py`, `app/db/credit_rules.py` (the shared
  in-progress rule). Not to be confused with `app/api/v1/transcripts.py`, which
  handles uploaded transcript files.

## Response (`200 OK`)

```json
{
  "curriculum": "CS25",
  "data_as_of": "2026-11-10T19:30:00Z",
  "summary": {
    "cum_gpa": 2.77,
    "earned_credits": 16.0,
    "transfer_credits": 3.0,
    "in_progress_credits": 4.0
  },
  "terms": [
    {
      "year": 2024,
      "term": "SPRG",
      "term_id": "2024SPRG",
      "status": "completed",
      "term_gpa": 2.14,
      "cum_gpa": 2.54,
      "attempted_credits": 10.0,
      "earned_credits": 6.0,
      "in_progress_credits": 0.0,
      "courses": [
        {
          "course_code": "CSCI 101",
          "title": "Introduction to Computer Science",
          "sub_type": "LECT",
          "section": "01",
          "credits": 3.0,
          "grade": "B",
          "credits_earned": 3.0,
          "counts_for_gpa": true,
          "is_latest_attempt": true,
          "is_transfer": false,
          "is_in_progress": false
        }
      ]
    }
  ]
}
```

A student who exists but has no enrollments gets `200` with `"terms": []`,
`cum_gpa: null` and zero credits.

## Fields

### `summary` (same figures as the dashboard)

| Field | Source |
|---|---|
| `cum_gpa` | `v_term_gpa.cum_gpa` of the latest term (by `term_order`); `null` with no GPA credits. Equals the dashboard `summary.cumulative_gpa`. |
| `earned_credits` | `v_term_gpa.cum_earned` of the latest term. Transfer and `P` credits included. Equals the dashboard `summary.credits_earned`. |
| `transfer_credits` | `v_term_gpa.cum_transfer` of the latest term. |
| `in_progress_credits` | Sum of `credits` over rows with `grade IS NULL AND credits > 0` (the shared rule). Equals the dashboard `summary.credits_in_progress`. |

### `terms[]` (chronological, by `terms.term_order`)

| Field | Meaning |
|---|---|
| `year`, `term` | Calendar year and season (`SPRG`, `SUMMER`, `FALL`). Order inside a year: SPRG, SUMMER, FALL. |
| `status` | `in_progress` when **no** row of the term has a grade yet, else `completed`. |
| `term_gpa`, `cum_gpa` | From `v_term_gpa` (cumulative as of that term, with the attempts replaced by then removed). `term_gpa` is `null` when the term has no GPA credits. |
| `attempted_credits` | `v_term_gpa.attempted` (non-transfer credits). **`0` for an in-progress term:** its credits are reported only in `in_progress_credits`. |
| `earned_credits` | `v_term_gpa.earned`. These do not have to add up to `summary.earned_credits`: a pass that is retaken later counts in its own term but is replaced in the cumulative figure. |
| `in_progress_credits` | The shared rule applied to the term's rows. These add up to `summary.in_progress_credits`. |

### `courses[]` (one row per component attempt, like the spreadsheet)

Every attempt is listed, including replaced ones, `W`/`WP`/`I`/`INC`, and
zero-credit LAB/TUT rows. Rows are ordered by course code, component and
section.

| Field | Meaning |
|---|---|
| `counts_for_gpa` | `true` only for the latest GPA-counting attempt of that course component. |
| `is_latest_attempt` | `false` when a later GPA-counting attempt of the same course component replaced it. Only grades that count in the GPA replace an earlier attempt: a `W`/`WP`/`I`/`INC`/`P`/`TR` never does. |
| `is_transfer` | `TR` row: earned, never in the GPA, not attempted. |
| `credits_earned` | From the view (official override if present, else `credits` when the grade is passing). |
| `is_in_progress` | `grade IS NULL` and either `credits > 0` (shared rule) or the term is in progress. So a zero-credit lab of the current term is in progress, and an ungraded zero-credit lab of a finished term is not. |

## Grade rules (from `grade_scale`)

| Grades | GPA | Earned |
|---|---|---|
| A+ … D | counts | yes |
| F, WF | counts (0 points) | no |
| P | never | yes |
| TR | never | yes (transfer) |
| W, WP, I, INC | never, and never replace an attempt | no |
| ungraded | never | no (in progress if `credits > 0`) |

Zero-credit rows are listed but carry no weight in any figure.

## Errors

| Status | Code | When |
|---|---|---|
| `401` | `unauthenticated` | Missing `X-Student-Id`, not exactly 9 digits (for example `101` instead of `000000101`), or `AUTH_MODE=none`. |
| `404` | `student_not_found` | A well-formed ID with no `students` row (same as the dashboard). |

## Queries

Three queries per request, whatever the number of terms, all in one
read-only `REPEATABLE READ` transaction so they see the same snapshot:

1. Student header and summary (`students` + latest `v_term_gpa` row +
   in-progress sum).
2. Term series (`v_term_gpa` joined to `terms`, plus per-term graded-row count
   and in-progress credits from `enrollments`).
3. All rows (`v_transcript`).

## Known limits

- A row with no grade inside an otherwise graded term (the sheet has about 40 of
  these) keeps the view's behaviour: its credits are in that term's
  `attempted_credits` **and** in `in_progress_credits`. The term's `status` is
  `completed`.
- `data_as_of` is the time the student's record was loaded
  (`students.created_at`), as on the dashboard.

## Tests

- `backend/app/tests/api/test_transcript_api.py`: a hand-worked record (its
  derivation is in the module docstring) covering repeats, a retake of one
  component only, zero-credit components, an in-progress term, transfer
  credits, W/WP/I, an empty student, unknown, malformed and missing IDs,
  leading zeros, SPRG/SUMMER/FALL order, consistency with the dashboard, no
  full ID in logs, and the 3-query bound.
- `backend/app/tests/api/test_transcript_demo_students.py`: loads the 8 demo
  students from the local sheet through the real loader and checks the API
  against `backend/tests/data/transcript_expected_gpa.json` (computed by
  `backend/scripts/hand_gpa.py`, which shares no code with the views) and
  against the dashboard. Skipped when the gitignored sheet is absent (as in CI).
