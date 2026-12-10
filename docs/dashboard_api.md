# Academic Dashboard, Eligible Courses & Async Transcript Upload APIs (Task 7.3)

This document specifies the student-scoped endpoints built in Task 7.3:

- `GET /api/v1/students/me/dashboard`
- `GET /api/v1/students/me/eligible-courses`
- `GET /api/v1/students/me/transcript` (Task 7.10, see [transcript_api.md](transcript_api.md))
- `POST /api/v1/transcripts/upload`
- `GET /api/v1/transcripts/uploads/{upload_id}`

---

## 1. Student Identity & Authentication Stand-In (`app/api/deps/identity.py`)

All `/students/me/...` and `/transcripts/...` endpoints resolve the caller's 9-digit text student ID (`^[0-9]{9}$`, preserving leading zeros) exclusively through `get_current_student_id()`. Student IDs are **never** read from request bodies or query parameters.

- **`AUTH_MODE=none` (default):** All unauthenticated calls return `401` with `{"error": {"code": "unauthenticated", "message": "Authentication required."}}`.
- **`AUTH_MODE=dev` (development only):** Accepts `X-Student-Id: <9-digit-id>` (`^[0-9]{9}$`). Startup fails fast via Pydantic validation if `AUTH_MODE=dev` while `ENVIRONMENT` is `staging` or `production`.
- **Demo login (Task 7.15, `AUTH_MODE=dev` only):** `POST /api/v1/auth/demo-login` with `{"student_id": "<9 digits>"}` checks that the student exists and returns `{"demo_mode": true, "curriculum": ..., "department": ...}`; the frontend then sends the ID as `X-Student-Id`. Malformed and unknown IDs both return the same `401 {"error": {"code": "unauthenticated", "message": "Unknown or invalid student ID."}}`; with `AUTH_MODE=none` it returns `404 feature_disabled`. This body field is only an existence check: student-scoped routes still take identity solely from `get_current_student_id()`. Anonymized data only; see [security.md](security.md).
- **Task 7.9 Replacement:** When real JWT/session authentication lands in Task 7.9, `get_current_student_id()` is the single swap point.

---

## 2. `GET /api/v1/students/me/dashboard`

Returns cumulative GPA, earned and in-progress credits, academic standing, and internship eligibility for the authenticated student without echoing `student_id`.

### Response (`200 OK`)

```json
{
  "curriculum": "CS25",
  "current_term": "2024SPRG",
  "gpa": 2.25,
  "earned_credits": 12.0,
  "in_progress_credits": 3.0,
  "standing": {
    "status": "good_standing",
    "rule_reference": "CS Old Bylaws, Article 30 (p. 16) & Article 18 (p. 12)"
  },
  "internship_eligibility": {
    "eligible": null,
    "reasons": [
      {
        "code": "rule_not_determined",
        "message": "No unambiguous internship credit/GPA threshold is defined for curriculum 'CS25' in the extracted governance documents (Guidelines for Internships V10.pdf specifies no credit threshold)."
      }
    ],
    "rule_reference": "Guidelines for Internships V10.pdf, pp. 4-6"
  },
  "data_as_of": "2026-11-10T19:30:00Z"
}
```

### Figures

- `gpa` and `earned_credits` come from the latest `v_term_gpa` row (by `terms.term_order`); `current_term` is that row's term.
- `in_progress_credits` sums `credits` over rows with `grade IS NULL AND credits > 0`, the shared rule in `app/db/credit_rules.py` that the transcript endpoint also uses. **Changed in Task 7.10:** the earlier rule also required `sub_type IN ('LECT', 'PRAC', 'PROJ')`, so an ungraded LAB or TUT that carries credits was left out. It now counts; zero-credit rows still add nothing. For the 48 seeded demo students and the 8 demo students from the anonymized sheet, the numbers are unchanged.
- The dashboard summary and the transcript `summary` always agree (`gpa` = `cum_gpa`, same `earned_credits` and `in_progress_credits`).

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

Feature-flagged by `TRANSCRIPT_UPLOAD_ENABLED` (default `False`; returns `404 feature_disabled` when disabled).

> **Important Note on Spreadsheet Import Coexistence:** Both the spreadsheet ingestion pipeline (`python -m app.ingestion.load_student_records`) and the background transcript upload worker write to the same `students`, `terms`, and `enrollments` tables via `prepare()` and `load_into_db()`. Keep `TRANSCRIPT_UPLOAD_ENABLED=False` in environments where student records are managed exclusively via bulk spreadsheet imports.

### Validation & Error Codes

- `401 unauthenticated` — Missing or invalid authentication / `X-Student-Id`.
- `404 feature_disabled` — `TRANSCRIPT_UPLOAD_ENABLED` is `False`.
- `404 upload_not_found` — Upload ID does not exist or belongs to another student.
- `413 file_too_large` — Streamed upload exceeds `TRANSCRIPT_MAX_MB` (enforced chunk-by-chunk without buffering the full body in memory).
- `415 unsupported_media_type` — File does not start with `%PDF-` magic bytes.
- `422 empty_file` / `invalid_pdf` — Empty upload (`0` bytes) or page count exceeds `TRANSCRIPT_MAX_PAGES`.
- Worker job failure `error_code` values: `unreadable_pdf` (corrupt or encrypted PDF), `student_mismatch` (transcript student ID does not match caller; zero academic table rows written), `job_timeout`, `processing_failed`.
