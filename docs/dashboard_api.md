# Academic Dashboard, Eligible Courses & Async Transcript Upload APIs (Task 7.3)

This document specifies the student-scoped endpoints built in Task 7.3:

- `GET /api/v1/students/me/dashboard` (chart-ready contract; see [dashboard_openapi.json](dashboard_openapi.json) and [dashboard_example.json](dashboard_example.json))
- `GET /api/v1/students/me/eligible-courses`
- `GET /api/v1/students/me/transcript` (Task 7.10, see [transcript_api.md](transcript_api.md))
- `POST /api/v1/transcripts/upload` *(disabled by default; strictly read-only on spreadsheet tables)*
- `GET /api/v1/transcripts/uploads/{upload_id}` *(disabled by default)*

---

## 1. Student Identity & Authentication Stand-In (`app/api/deps/identity.py`)

All `/students/me/...` and `/transcripts/...` endpoints resolve the caller's 9-digit text student ID (`^[0-9]{9}$`, preserving leading zeros) exclusively through `get_current_student_id()`. Student IDs are **never** read from request bodies or query parameters, never echoed in dashboard/transcript JSON responses, and always masked (`******101`) in logs via `mask_student_id()`.

- **`AUTH_MODE=none` (default):** All unauthenticated calls return `401` with `{"error": {"code": "unauthenticated", "message": "Authentication required."}}`.
- **`AUTH_MODE=dev` (development only):** Accepts `X-Student-Id: <9-digit-id>` (`^[0-9]{9}$`). Startup fails fast via Pydantic validation if `AUTH_MODE=dev` while `ENVIRONMENT` is `staging` or `production`.
- **Demo login (Task 7.15, `AUTH_MODE=dev` only):** `POST /api/v1/auth/demo-login` with `{"student_id": "<9 digits>"}` checks that the student exists and returns `{"demo_mode": true, "curriculum": ..., "department": ...}`; the frontend then sends the ID as `X-Student-Id`. Malformed and unknown IDs both return the same `401 {"error": {"code": "unauthenticated", "message": "Unknown or invalid student ID."}}`; with `AUTH_MODE=none` it returns `404 feature_disabled`. Anonymized data only; see [security.md](security.md).
- **Task 7.9 Replacement:** When real JWT/session authentication lands in Task 7.9, `get_current_student_id()` is the single swap point.

---

## 2. `GET /api/v1/students/me/dashboard`

Returns the chart-ready academic dashboard for the authenticated student without echoing `student_id`. All reads go through the `StudentRecordsRepository` Protocol (`app/db/student_records_repository.py`) inside a single `REPEATABLE READ READ ONLY` transaction (`O(1)` queries regardless of term or course count), so swapping the imported spreadsheet tables for a future university SIS backend only changes the repository implementation.

- **OpenAPI schema:** [docs/dashboard_openapi.json](dashboard_openapi.json)
- **Full example JSON:** [docs/dashboard_example.json](dashboard_example.json)

### Key Sections & Rules

| Section | Contents & Rules |
| --- | --- |
| `student` | `{ curriculum, department }` (never echoes `student_id`). |
| `summary` | `cumulative_gpa`, `credits_earned`, `credits_attempted` (excludes ungraded in-progress credits and transfer credits), `credits_in_progress` (shared rule in `app/db/credit_rules.py`: `grade IS NULL AND credits > 0`), and `gpa_basis` (`"provisional"` until Task 2.11 rules are formally confirmed). Matches `/students/me/transcript`'s `summary` (`cum_gpa`, `earned_credits`, `in_progress_credits`). |
| `terms` | Chronological calendar order (`SPRG`, `SUMMER`, `FALL` within each year via `terms.term_order`). Each entry carries `year`, `term`, `term_id`, `term_gpa`, `cum_gpa`, `credits_earned`, `credits_attempted` (`0.0` when `in_progress`), `credits_in_progress`, and `status` (`"complete"` or `"in_progress"` when no row in the term has a grade yet). A student with zero enrollments returns `terms: []` and `current_term: null` (never an error). |
| `grade_distribution` | Counts per grade across historical graded course attempts — one count per `(term_id, course_id)` so a course with lecture + lab counts once (priority: credit-bearing first, then `LECT > PROJ > PRAC > LAB > TUT`, then latest `enrollment_id`). Zero-count grades are omitted; keys are ordered by the canonical grade scale. |
| `current_courses` | Courses currently in progress (`grade IS NULL` in an `in_progress` term, or any stray ungraded row with `credits > 0`), collapsed per `(term_id, course_id)` so each course counts once. Zero-credit courses (such as `MATH 100` or `ENGL 001`–`003`) are shown with `credits: 0.0` and excluded from credit totals and GPA. |
| `degree_progress` | Per-category progress (`university`, `faculty`, `core`, `elective`, `free`, `other`) via `app.services.degree_audit.load_audit` **only** when a confirmed plan matches the student's curriculum and bylaws cohort (`CS25` / Fall 2025+ cohorts on 2025-2026 plans). Artificial Intelligence, Biomedical Informatics, and pre-2025 (Old Bylaws) cohorts without a loaded Old Bylaws plan return `{"available": false, "reason": "...", "categories": []}` — never guessing or substituting the CS plan. |
| `standing` & `internship_eligibility` | Cited bylaw evaluations from `app/services/rules.py` (see below). |
| `data_source`, `demo_mode`, `data_as_of`, `generated_at` | Provenance metadata (`"demo_anonymized"` for imported spreadsheet students, `"synthetic_demo"` for `990000001`–`990000099`, `demo_mode: true` when `AUTH_MODE=dev`, and UTC `generated_at`). |

### Cited Rules (`app/services/rules.py`)

1. **Academic Standing (`STANDING_RULE_REFERENCE`):**
   - **Source:** `CS Old Bylaws.pdf` (`backend/data/extracted/CS Old Bylaws.md`), Article 30 ("مادة (30): الإنذار الأكاديمي وقواعد الفصل من الدراسة", p. 16) & Article 18 (p. 12).
   - **Threshold:** `gpa >= 2.00` -> `"good_standing"`; `gpa < 2.00` -> `"probation"`; `gpa is None` -> `null`.
2. **Internship Eligibility:**
   - **Sources:** `Guidelines for Internships V10.pdf` (pp. 4-6, defines credit/hour mappings and 3-phase workflow but no credit/GPA threshold) and `CS Old Bylaws.pdf` (Course Table p. 21 `CSCI 490` prerequisite `Senior Standing`, Article 24 pp. 14-15 defining Senior Standing as `>= 106` earned credits under the 135-credit old CS bylaws vs. `>= 96` credits in `prereq_eligibility.py` for the 2025 bylaws).
   - When no unambiguous rule applies to the student's curriculum, returns `eligible: null` with reason code `rule_not_determined`.

---

## 3. `GET /api/v1/students/me/eligible-courses`

Evaluates the full course catalog in memory after a constant number of bulk SQL queries (`O(1)` queries regardless of catalog size).

### Query Parameters

- `include_conditional` (`bool`, default `true`): Include courses requiring placement tests, advisor/instructor approval, or non-transcript checks.
- `in_plan_only` (`bool`, default `false`): Restrict output to courses belonging to the student's degree plan.

### Response (`200 OK`)

```json
{
  "plan_available": true,
  "eligible": [
    {
      "course_code": "CSCI 350",
      "title": "Embedded Systems",
      "credits": 3.0,
      "in_degree_plan": true,
      "retake": false,
      "corequisites_needed": ["CSCI 351"]
    }
  ],
  "conditional": [
    {
      "course_code": "ENGL 001",
      "title": "Remedial English Placement",
      "credits": 0.0,
      "in_degree_plan": true,
      "retake": false,
      "corequisites_needed": [],
      "reasons": ["PLACEMENT"]
    }
  ]
}
```

---

## 4. Async Transcript Upload (`POST /api/v1/transcripts/upload` & `GET /api/v1/transcripts/uploads/{upload_id}`)

Feature-flagged by `TRANSCRIPT_UPLOAD_ENABLED` (**default `False`**; returns `404 feature_disabled` when disabled).

> **Spreadsheet Protection Guarantee (Issue #33):** Student records are managed exclusively via the bulk spreadsheet import (`python -m app.ingestion.load_student_records`). Even if `TRANSCRIPT_UPLOAD_ENABLED=True` is set in a dev or test environment, the background worker **never writes to `students`, `terms`, `enrollments`, or `courses`** — after PDF validation and student-ID ownership checks, jobs terminate with `status="failed"` and `error_code="imported_data_readonly"`, leaving all imported rows untouched.

### Validation & Error Codes

- `401 unauthenticated` — Missing or invalid authentication / `X-Student-Id`.
- `404 feature_disabled` — `TRANSCRIPT_UPLOAD_ENABLED` is `False` (default).
- `404 upload_not_found` — Upload ID does not exist or belongs to another student.
- `413 file_too_large` — Streamed upload exceeds `TRANSCRIPT_MAX_MB` (enforced chunk-by-chunk without buffering the full body in memory).
- `415 unsupported_media_type` — File does not start with `%PDF-` magic bytes.
- `422 empty_file` / `invalid_pdf` — Empty upload (`0` bytes) or page count exceeds `TRANSCRIPT_MAX_PAGES`.
- Worker job failure `error_code` values: `unreadable_pdf` (corrupt or encrypted PDF), `student_mismatch` (transcript student ID does not match caller), `imported_data_readonly` (writes to spreadsheet-owned student tables are blocked), `job_timeout`, `processing_failed`.
