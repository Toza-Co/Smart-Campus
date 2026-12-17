# Degree audit

`GET /api/v1/students/me/degree-audit` shows the logged-in student's progress
against their degree plan: what is done, what is missing, and where each
missing rule comes from in the bylaws.

- Code: `backend/app/api/v1/student_degree_audit.py` (route),
  `backend/app/services/degree_audit.py` (logic and loaders),
  `backend/app/schemas/degree_audit.py` (response).
- The audit rules themselves (`all_of`, `choose_credits`, `choose_n`,
  `any_course`, nested pools, consumption, placement) are described at the top
  of `degree_audit.py`. `evaluate_audit` is pure: no database, no HTTP.

## Who it is for

The student comes only from the login (`get_current_student_id`; in
`AUTH_MODE=dev` the `X-Student-Id` header). The route takes no student id
parameter, so a student can only see their own audit.

The older `GET /api/v1/advising/students/{student_id}/degree-audit?program=...`
audits any student and is **administrators only**: in `AUTH_MODE=dev` the
`X-Admin-Email` header must belong to a `users` row with `role = 'admin'`.
Everyone else, students included, gets 401 or 403. Task 7.9 replaces both
stand-ins with real authentication.

## Finding the plan

`student_plan_map` maps the student's `program` and `major` to a plan
(see [schema.md](schema.md)). Text is compared case-insensitively with spaces
normalised. The exact `(program, major)` row wins, then a `(program, any major)`
row.

| Program | Major | Plan |
|---|---|---|
| Artificial Intelligence | any | `AI` / `general` |
| Biomedical Informatics | any | `BMD` / `general` |
| Cybersecurity | any | `CSEC` / `general` |
| Computer Science | none, or one that names no track | `CS` / `general` (shared core) |
| Computer Science | Data Engineering | `CS` / `data_engineering` |
| Computer Science | Media Informatics | `CS` / `media_informatics` |
| Computer Science | Software Engineering | `CS` / `software_engineering` |
| Computer Science | Quantum Computing | `CS` / `quantum_computing` |

The catalog year is the newest loaded for that program and track.

### Computer Science with no major

Computer Science has four track plans. A CS student whose major does not name
a track gets the **CS shared core** (`CS` / `general`): the requirements every
track has in common, 123 credits for the 2025 bylaws (138 minus the track's
"Compulsory: 6" and its 9-credit track pool). The track is never guessed. The
response carries this warning:

> No track is recorded for your major, so this audit covers only the
> requirements shared by every track of your program. Track courses are not
> included; ask your academic adviser to record your track.

Track courses the student already took show up in `unused_courses`.

The shared-core plan is written by the plan loader with `--core-plan general`.
Load the CS plan with it, or CS students without a track get
"plan not available":

```bash
python -m app.ingestion.load_academic_plan -i <cs bylaws markdown> --program CS \
    --program-name "Computer Science" --catalog-year 2025-2026 \
    --pages 24-28 --shared-pages 24-25,28 --core-plan general
```

The same default applies everywhere a CS plan is picked without a track:

- the admin route without `track` uses `general` when it exists;
- the dashboard already prefers a `general` plan.

Eligible courses still uses its own choice (the first track by name).

Students loaded from the records export have no `program` or `major` at all
(the export has only a curriculum), so they are not mapped and get
"plan not available" until the program is recorded.

## Plan not available

When no plan is mapped, or the mapped plan is not loaded, the answer is HTTP
200 with only:

```json
{
  "status": "plan_not_available",
  "message": "A degree plan is not available for your program yet. Please contact your academic adviser."
}
```

No audit fields are included. An unknown student gets 404 `student_not_found`.

## The audit response

```json
{
  "status": "partial",
  "program_code": "CS",
  "track": "software_engineering",
  "catalog_year": "2025-2026",
  "total_required": 138.0,
  "total_earned": 135.0,
  "total_missing": 3.0,
  "requirements": [
    {
      "name": "Compulsory: 38 credit hours",
      "category": "core",
      "rule_type": "all_of",
      "status": "unmet",
      "required_credits": 38.0,
      "earned_credits": 35.0,
      "missing_credits": 3.0,
      "used_courses": [{"code": "CSC 101", "grade": "A", "credits": 3.0}],
      "missing_courses": ["CSC 221"],
      "review_courses": [],
      "notes": [],
      "citation": {"source_file": "cs_new_bylaws_25.md", "article": "36", "page": 25},
      "children": []
    }
  ],
  "unused_courses": [],
  "in_progress": [],
  "warnings": []
}
```

(Shortened: a real answer lists every requirement and every used course.)

- `status` (overall and per requirement): `satisfied`, `partial`, `unmet`, or
  `review` (an adviser must confirm something, such as a missing zero-credit
  placement course).
- `missing_courses`: listed courses not completed. `review_courses`: missing
  placement courses.
- `unused_courses`: completed courses no requirement used (for example a
  course beyond a full elective pool). They do not count toward
  `total_earned`.
- `in_progress`: registered courses with no grade yet. They are listed only and
  never credited.
- The response never contains the student ID, name or email.

## Citations

Every requirement that is not `satisfied` carries
`{"source_file", "article", "page"}`:

- `source_file` and `page`: the plan document and the page of the requirement
  table, as recorded by the plan loader.
- `article`: the bylaws article heading above the table (`مادة (36)` → `"36"`),
  stored in `degree_requirements.article` by the loader. In the 2025 bylaws each
  program's requirement tables sit under one "courses of the program" article:
  CS 36, AI 42, BMD 48, CSEC 54. A plan loaded from a source without the heading
  gets `"article": null`; it is never filled in by hand or guessed.

Plans loaded before migration `0011` have `article = NULL` until the plan
loader is run again (it rewrites the plan, so re-running is safe).

## Which courses count as completed

The same rules as the transcript (task 7.10), read from `v_transcript`:

- The **latest** grade-counting attempt of each course component wins. A
  fail followed by a pass completes the course; a pass followed by a later
  `F` or `WF` does not.
- `W`, `WP`, `I` and `INC` never complete a course and never replace an
  earlier attempt.
- Transfer (`TR`) and pass (`P`) complete a course.
- If a course has a credit-bearing component, only a credit-bearing pass
  completes it.
- Ungraded credit-bearing rows (`grade IS NULL AND credits > 0`) are in
  progress: listed under `in_progress`, never credited.

The dashboard's plan progress and the admin route still use
`v_completed_courses` (best passing grade of any attempt), which differs only
for a pass followed by a later fail.

## Privacy

The audit is never logged or sent to the LLM. The route logs only the program,
track, overall status and number of requirements. Demos and tests use only the
synthetic students `990000001`–`990000099`; the audit edge cases are students
`990000049`–`990000056` ([demo_data.md](demo_data.md)).
