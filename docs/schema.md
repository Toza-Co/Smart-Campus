# Database Schema Reference

This document describes the PostgreSQL 16 (`pgvector/pgvector:pg16`) schema managed by `python -m app.db.migrate` (`app.ingestion.store.migrate_database`). The schema contains **23 base tables** and **3 views**.

---

## Migration Runner & Rules (`schema_migrations`)

1. **Checksum-tracked versioned migrations (`backend/scripts/migrations/`):**
   - File names must match `^\d{4}_[a-z0-9_]+\.sql$` and are applied in lexical order.
   - Each versioned migration runs **once** inside a transaction and is recorded in `schema_migrations(filename TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())`.
   - `pg_advisory_lock(726001)` serialises concurrent runners, and the lock is released in a `finally` block.
   - The checksum is the SHA-256 of the file contents as UTF-8, with `\r\n` normalised to `\n` so LF and CRLF checkouts match.
   - **Never edit an applied migration.** `pending_migrations` raises `MigrationError` if an applied file's checksum changes, if an applied file disappears from disk, or if a newly added file sorts before the last applied migration. Add a new numbered migration (`0007_...sql`, etc.) instead.
2. **Repeatable scripts (`backend/scripts/repeatable/`):**
   - Every `*.sql` file in the directory is executed in lexical order on every migration run, after the pending versioned migrations, each inside its own transaction.
   - Repeatable scripts are not checksum-tracked and must be idempotent (`ON CONFLICT DO UPDATE`, `CREATE OR REPLACE VIEW`, etc.). The current files are `R001_grade_scale.sql` and `R002_views.sql`.

### Migration Chain Overview

| File | Type | Objects created or maintained |
| --- | --- | --- |
| `schema_migrations` | Runner | `schema_migrations(filename, checksum, applied_at)` |
| `0001_campus_knowledge.sql` | Versioned | `campus_knowledge` (1024-dimension `BAAI/bge-m3` embeddings + HNSW cosine index) |
| `0002_catalog.sql` | Versioned | `grade_scale`, `courses`, `course_codes`, `course_relations`, `assert_course_code_primary()` and `trg_course_code_primary` |
| `0003_prerequisites.sql` | Versioned | `prerequisite_groups`, `course_prerequisites`, `course_prerequisite_conditions` |
| `0004_degree_plans.sql` | Versioned | `programs`, `degree_plans`, `degree_requirements`, `degree_requirement_courses`, `degree_requirement_patterns` |
| `0005_student_records.sql` | Versioned | `students`, `terms`, `enrollments`, `test_scores`, `term_summaries`, `sync_enrollment_transfer()` and `trg_enrollment_transfer` |
| `0006_chat_persistence.sql` | Versioned | `users`, `chat_sessions`, `chat_messages`, `message_feedback` |
| `0011_degree_audit_article_and_plan_map.sql` | Versioned | `degree_requirements.article`; `student_plan_map` (program/major → degree plan) with its seed rows |
| `0012_knowledge_source_type.sql` | Versioned | `campus_knowledge.source_type`, `campus_knowledge.source_month`, `campus_knowledge_source_type_idx` (Task 2.16) |
| `0013_user_student_link.sql` | Versioned | `users.student_id` (user → student link for chat session ownership, Task 7.8) |
| `R001_grade_scale.sql` | Repeatable | Seeds and maintains the `grade_scale` policy rows |
| `R002_views.sql` | Repeatable | Views `v_transcript`, `v_term_gpa`, `v_completed_courses` |

> **Note on user-to-student linking:** `0006_chat_persistence.sql` deferred this link to authentication work. Task 7.8 added it in `0013_user_student_link.sql` (`users.student_id`), because chat session ownership needs it before Task 7.9. Task 7.9 may keep or replace it.

---

## RAG Knowledge Store (`0001_campus_knowledge.sql`)

### `campus_knowledge`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `chunk_id` | `text` | `NOT NULL` | — | `PRIMARY KEY`; stable id in the form `<source_file>#<index:04d>` |
| `domain` | `text` | `NOT NULL` | — | `CHECK (domain IN ('advising', 'internships'))` |
| `department` | `text` | `NULL` | `NULL` | Optional department filter |
| `academic_year` | `text` | `NULL` | `NULL` | e.g. `'2024-2025'` |
| `source_file` | `text` | `NOT NULL` | — | Source document name |
| `chunk_index` | `integer` | `NOT NULL` | — | Zero-based chunk position in the source |
| `content` | `text` | `NOT NULL` | — | Original, unmodified text |
| `content_hash` | `text` | `NOT NULL` | — | SHA-256 of `content`, used for incremental reloads |
| `language` | `text` | `NULL` | `NULL` | `'ar'`, `'en'`, or `'mixed'` |
| `token_count` | `integer` | `NOT NULL` | — | Token count of `content` |
| `embedding` | `vector(1024)` | `NOT NULL` | — | Dense `BAAI/bge-m3` embedding |
| `source_type` | `text` | `NOT NULL` | `'document'` | `CHECK (source_type IN ('document', 'teams_qa'))`; `teams_qa` = past internship Q&A pair (0012, see [teams_qa_ingest.md](teams_qa_ingest.md)) |
| `source_month` | `text` | `NULL` | `NULL` | `'YYYY-MM'` of a Teams Q&A pair; `NULL` for documents (0012) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Insert timestamp |
| `updated_at` | `timestamptz` | `NOT NULL` | `now()` | Last upsert timestamp |

### `campus_knowledge` indexes

| Index | Method | Columns / predicate | Purpose |
| --- | --- | --- | --- |
| `campus_knowledge_embedding_hnsw_idx` | HNSW | `embedding vector_cosine_ops` | Approximate nearest-neighbour cosine search (`m = 16`, `ef_construction = 64`) |
| `campus_knowledge_domain_idx` | B-tree | `(domain)` | Domain-filtered knowledge retrieval |
| `campus_knowledge_source_file_idx` | B-tree | `(source_file)` | Per-document reload and pruning |
| `campus_knowledge_source_type_idx` | B-tree | `(source_type)` | Separate the document and Teams Q&A sources (0012) |

---

## Catalog, Prerequisites & Degree Plans (`0002`–`0004`)

### Catalog Tables (`0002_catalog.sql`)

#### `grade_scale`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `grade` | `text` | `NOT NULL` | — | `PRIMARY KEY` |
| `quality_points` | `numeric(4,2)` | `NULL` | `NULL` | `NULL` for results that carry no grade points |
| `counts_in_gpa` | `boolean` | `NOT NULL` | `TRUE` | Whether the grade enters GPA credits and quality points |
| `is_passing` | `boolean` | `NULL` | `NULL` | Whether the grade earns credits; `NULL` means not yet decided |

`R001_grade_scale.sql` seeds the following **19** grades. It inserts missing rows and only fills `is_passing` when it is still `NULL`, so manual corrections to `quality_points`, `counts_in_gpa`, or `is_passing` survive subsequent runs.

| Grade | Quality points | Counts in GPA | Passing |
| --- | --- | --- | --- |
| `A+` | 4.00 | yes | yes |
| `A` | 4.00 | yes | yes |
| `A-` | 3.70 | yes | yes |
| `B+` | 3.30 | yes | yes |
| `B` | 3.00 | yes | yes |
| `B-` | 2.70 | yes | yes |
| `C+` | 2.30 | yes | yes |
| `C` | 2.00 | yes | yes |
| `C-` | 1.70 | yes | yes |
| `D+` | 1.30 | yes | yes |
| `D` | 1.00 | yes | yes |
| `F` | 0.00 | yes | no |
| `WF` | 0.00 | yes | no |
| `P` | — | no | yes |
| `TR` | — | no | yes |
| `W` | — | no | no |
| `WP` | — | no | no |
| `I` | — | no | no |
| `INC` | — | no | no |

> `NP`, `IP`, `AU`, and `EX` are **not** seeded. Because `enrollments.grade` references `grade_scale(grade)`, adding one of them requires inserting the row first.

#### `courses`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `course_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY`; stable identity used by prerequisites, degree requirements, and enrollments |
| `canonical_code` | `text` | `NOT NULL` | — | `UNIQUE`; `CHECK` matches `^[A-Z]{2,5} [0-9]{3,4}[A-Z]?$` |
| `title` | `text` | `NOT NULL` | — | Course title |
| `sub_type` | `text` | `NULL` | `NULL` | `CHECK (sub_type IN ('LECT', 'TUT', 'LAB', 'PRAC', 'PROJ'))` |
| `default_credits` | `numeric(5,2)` | `NOT NULL` | `3.00` | `CHECK (default_credits >= 0)` |
| `is_stub` | `boolean` | `NOT NULL` | `FALSE` | True when the course was created only because a transcript or prerequisite referenced an unknown code |

#### `course_codes`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `code` | `text` | `NOT NULL` | — | `PRIMARY KEY`; `CHECK` matches `^[A-Z]{2,5} [0-9]{3,4}[A-Z]?$` |
| `course_id` | `bigint` | `NOT NULL` | — | `REFERENCES courses(course_id) ON DELETE CASCADE` |
| `is_primary` | `boolean` | `NOT NULL` | `FALSE` | Exactly one primary code per course that has codes |
| `program_code` | `text` | `NULL` | `NULL` | Program-specific variant, e.g. `'AI'`; `CHECK (program_code IS NULL OR program_code ~ '^[A-Z]{2,5}$')` |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Insert timestamp |

- `uq_course_codes_one_primary` is a partial unique index on `(course_id) WHERE is_primary`.
- `idx_course_codes_course` supports `course_id` lookups; `idx_course_codes_program` is a partial B-tree on `program_code` where it is not null.
- `trg_course_code_primary` (`AFTER INSERT OR DELETE OR UPDATE`) calls `assert_course_code_primary()`. For every affected course that still has code rows, it requires exactly one primary code and requires that primary code to equal `courses.canonical_code`. A course with zero codes is allowed only as a short-lived merge state.

#### `course_relations`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `left_code` | `text` | `NOT NULL` | — | `REFERENCES course_codes(code) ON DELETE CASCADE` |
| `right_code` | `text` | `NOT NULL` | — | `REFERENCES course_codes(code) ON DELETE CASCADE` |
| `kind` | `text` | `NOT NULL` | — | `CHECK (kind IN ('identity', 'program_variant', 'cross_list', 'explicit_alias'))` |
| `source` | `text` | `NULL` | `NULL` | Provenance of the relation |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Insert timestamp |

`PRIMARY KEY (left_code, right_code, kind)` plus `CHECK (left_code < right_code)` keep each relation undirected and unique. `idx_course_relations_right` supports reverse lookups. Shared `course_id` remains the join authority for course identity; this table records provenance.

### Prerequisite Tables (`0003_prerequisites.sql`)

Prerequisite rules use **conjunctive normal form**: every group of a course must be satisfied (AND between groups), while any single edge inside a group is enough (OR between edges). For example, `CSC 410 needs CSC 310 AND (CSC 320 OR CSC 330)` is stored as two groups: `[CSC 310]` and `[CSC 320, CSC 330]`.

- **`prerequisite_groups`:** one row per AND-group.
  - `group_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `course_id BIGINT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE`
  - `note TEXT`, `source_file TEXT`, `source_page INTEGER`
  - `UNIQUE (group_id, course_id)` so `course_prerequisites` can use a composite foreign key.
  - Index: `idx_prereq_groups_course (course_id)`.
- **`course_prerequisites`:** one course edge in a group.
  - `group_id BIGINT NOT NULL`, `course_id BIGINT NOT NULL`, `requires_course_id BIGINT NOT NULL REFERENCES courses(course_id)`
  - `type TEXT NOT NULL CHECK (type IN ('prerequisite', 'corequisite'))`; `corequisite` means completed **or** taken in the same term.
  - `min_grade TEXT REFERENCES grade_scale(grade)` (optional).
  - `PRIMARY KEY (group_id, requires_course_id)`
  - `FOREIGN KEY (group_id, course_id) REFERENCES prerequisite_groups(group_id, course_id) ON DELETE CASCADE`
  - `CHECK (course_id <> requires_course_id)`
  - Index: `idx_prereq_requires (requires_course_id)`.
- **`course_prerequisite_conditions`:** at most one non-course condition row per course.
  - `course_id BIGINT PRIMARY KEY REFERENCES courses(course_id) ON DELETE CASCADE`
  - `min_standing TEXT CHECK (min_standing IN ('Freshman', 'Sophomore', 'Junior', 'Senior'))`
  - `min_credits INTEGER CHECK (min_credits IS NULL OR min_credits >= 0)`
  - `non_course_alternative TEXT`, `non_course_text TEXT`, `raw_text TEXT`
  - `source_file TEXT`, `source_page INTEGER`
  - `app.services.prereq_eligibility` evaluates standing, completed credits, and non-course alternatives; non-course alternatives that the transcript cannot prove are returned as review conditions.

### Degree Plan Tables (`0004_degree_plans.sql`)

- **`programs`:** degree programs.
  - `program_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `code TEXT NOT NULL UNIQUE`, `name TEXT NOT NULL`
- **`degree_plans`:** one plan per program, track, and catalog year.
  - `plan_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `program_id INTEGER NOT NULL REFERENCES programs(program_id) ON DELETE CASCADE`
  - `track TEXT NOT NULL DEFAULT 'general'`
  - `catalog_year TEXT NOT NULL`
  - `total_credits NUMERIC(6,2) NOT NULL CHECK (total_credits > 0)`
  - `source_file TEXT`
  - `UNIQUE (program_id, track, catalog_year)`
- **`degree_requirements`:** one rule bucket inside a plan; buckets may nest.
  - `requirement_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `plan_id INTEGER NOT NULL REFERENCES degree_plans(plan_id) ON DELETE CASCADE`
  - `category TEXT NOT NULL CHECK (category IN ('university', 'faculty', 'core', 'elective', 'free', 'other'))`
  - `name TEXT NOT NULL`
  - `rule_type TEXT NOT NULL CHECK (rule_type IN ('all_of', 'choose_credits', 'choose_n', 'any_course'))`
  - `min_credits NUMERIC(5,2) NOT NULL CHECK (min_credits >= 0)`
  - `max_credits NUMERIC(5,2)`, `choose_n INTEGER`
  - `note TEXT`, `source_file TEXT`, `source_page INTEGER`
  - `article TEXT` (`0011`): bylaws article number from the source heading above the requirement table (`مادة (36)` → `'36'`), written by the plan loader; `NULL` when the source has none. Never guessed.
  - `parent_requirement_id INTEGER REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE`
  - `CHECK (max_credits IS NULL OR max_credits >= min_credits)`
  - `CHECK (rule_type <> 'choose_n' OR (choose_n IS NOT NULL AND choose_n >= 1))`
  - `CHECK (rule_type = 'choose_n' OR choose_n IS NULL)`
  - Indexes: `idx_degree_req_plan (plan_id)`, `idx_degree_req_parent (parent_requirement_id)`.
  - `rule_type` semantics: `all_of` = every listed course; `choose_credits` = earn `min_credits` from the listed courses; `choose_n` = pass `choose_n` listed courses; `any_course` = earn `min_credits` from courses matching the patterns (no patterns means any catalog course).
- **`degree_requirement_courses`:** explicit courses listed by a requirement.
  - `requirement_id INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE`
  - `course_id BIGINT NOT NULL REFERENCES courses(course_id)`
  - `placement_gated BOOLEAN NOT NULL DEFAULT FALSE` (zero-credit placement or remedial courses)
  - `PRIMARY KEY (requirement_id, course_id)`
  - Index: `idx_degree_req_course_course (course_id)`.
- **`degree_requirement_patterns`:** wildcard rules for `any_course` requirements.
  - `pattern_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY`
  - `requirement_id INTEGER NOT NULL REFERENCES degree_requirements(requirement_id) ON DELETE CASCADE`
  - `subject_prefix TEXT`, `min_level INTEGER`, `max_level INTEGER`
  - `CHECK (min_level IS NULL OR max_level IS NULL OR max_level >= min_level)`
  - Index: `idx_degree_req_patterns (requirement_id)`.
- **`student_plan_map`** (`0011`): maps `students.program` / `students.major` to a plan for `GET /api/v1/students/me/degree-audit` ([degree_audit.md](degree_audit.md)).
  - `program_text TEXT NOT NULL`, `major_text TEXT NOT NULL DEFAULT ''`, both normalised (lower case, trimmed, single spaces; enforced by `CHECK`); `major_text = ''` matches any major.
  - `program_code TEXT NOT NULL`, `track TEXT NOT NULL DEFAULT 'general'`, `catalog_year TEXT` (`NULL` = newest), `note TEXT`. Plain text, no foreign key, so the map can exist before plans are loaded.
  - `PRIMARY KEY (program_text, major_text)`.
  - Lookup: exact `(program, major)` first, then `(program, '')`. No match, or a mapped plan that is not loaded, gives `plan_not_available`.
  - Seed rows: Artificial Intelligence → `AI/general`, Biomedical Informatics → `BMD/general`, Cybersecurity → `CSEC/general`, Computer Science + major Data Engineering / Media Informatics / Software Engineering / Quantum Computing → the matching CS track. Computer Science with no major (or a major that names no track) → `CS/general`, the shared core the loader writes with `--core-plan general`.

---

## Student Records & Views (`0005_student_records.sql`, `R002_views.sql`)

The student records schema stores student profiles, academic terms, course enrollments, placement/standardized test scores, and official term summaries. The repeatable views provide transcript rendering, component-aware repeat replacement, GPA calculation, completed-course detection, and prerequisite/degree-audit input.

### Entity-Relationship Diagram

```mermaid
erDiagram
    students ||--o{ enrollments : "enrolls in (ON DELETE CASCADE)"
    students ||--o{ test_scores : "takes (ON DELETE CASCADE)"
    students ||--o{ term_summaries : "summarized by (ON DELETE CASCADE)"
    terms ||--o{ enrollments : "hosts"
    terms ||--o{ term_summaries : "summarizes"
    courses ||--o{ enrollments : "canonical course_id"
    course_codes ||--o{ enrollments : "transcript course_code"
    grade_scale |o--o{ enrollments : "graded with"

    students {
        bigint student_id PK
        text full_name "NULL"
        text previous_school "NULL"
        text program "NULL"
        text major "NULL"
        text degree_awarded "NULL"
        text curriculum "NULL"
        text department "NULL"
        timestamptz created_at "NOT NULL DEFAULT now()"
    }

    terms {
        text term_id PK "e.g. 2023FALL"
        text academic_year "NOT NULL e.g. 2023-2024"
        text season "NOT NULL CHECK (FALL, SPRG, SUMMER)"
        integer term_order UK "NOT NULL UNIQUE"
    }

    enrollments {
        bigint enrollment_id PK "GENERATED ALWAYS AS IDENTITY"
        bigint student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text term_id FK "NOT NULL REFERENCES terms(term_id)"
        bigint course_id FK "NOT NULL REFERENCES courses(course_id)"
        text course_code FK "NOT NULL REFERENCES course_codes(code)"
        text sub_type "NOT NULL CHECK (LECT, TUT, LAB, PRAC, PROJ)"
        text section "NOT NULL"
        text curriculum "NULL"
        text department "NULL"
        numeric credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        text grade FK "NULL REFERENCES grade_scale(grade)"
        boolean is_in_progress "GENERATED ALWAYS AS (grade IS NULL) STORED"
        numeric credits_earned "NULL CHECK (>= 0)"
        numeric quality_points "NULL CHECK (>= 0)"
        boolean is_transfer "NOT NULL DEFAULT FALSE"
    }

    test_scores {
        bigint test_id PK "GENERATED ALWAYS AS IDENTITY"
        bigint student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text test_name "NOT NULL"
        date test_date "NULL"
        numeric score "NULL CHECK (>= 0)"
    }

    term_summaries {
        bigint student_id PK,FK "REFERENCES students(student_id) ON DELETE CASCADE"
        text term_id PK,FK "REFERENCES terms(term_id)"
        numeric attempted_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric earned_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric total_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric gpa_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric transfer_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric quality_points "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric term_gpa "NULL CHECK (>= 0)"
        numeric cum_attempted_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_earned_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_total_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_gpa_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_transfer_credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_quality_points "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric cum_gpa "NULL CHECK (>= 0)"
    }
```

### Student Record Tables (`0005_student_records.sql`)

#### `students`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `student_id` | `bigint` | `NOT NULL` | — | `PRIMARY KEY`; source student identifier |
| `full_name` | `text` | `NULL` | `NULL` | Optional name (anonymized exports may omit it) |
| `previous_school` | `text` | `NULL` | `NULL` | High school or transfer institution |
| `program` | `text` | `NULL` | `NULL` | Program string from the transcript export |
| `major` | `text` | `NULL` | `NULL` | Major string from the transcript export |
| `degree_awarded` | `text` | `NULL` | `NULL` | Conferred degree title, `NULL` until graduation |
| `curriculum` | `text` | `NULL` | `NULL` | Curriculum from the student's latest term in the export |
| `department` | `text` | `NULL` | `NULL` | Department from the student's latest term in the export |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Insert timestamp |

There are no `program_code` or `plan_id` columns on `students`; the raw `program` and `major` strings are stored instead.

#### `terms`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `term_id` | `text` | `NOT NULL` | — | `PRIMARY KEY` (e.g. `'2023FALL'`, `'2023SPRG'`) |
| `academic_year` | `text` | `NOT NULL` | — | Academic year label (e.g. `'2023-2024'`) |
| `season` | `text` | `NOT NULL` | — | `CHECK (season IN ('FALL', 'SPRG', 'SUMMER'))` |
| `term_order` | `integer` | `NOT NULL` | — | `UNIQUE` chronological sort key |

#### `enrollments`

- **Attempt grain:** one row per `(student, term, course, component, section)`.
- **Attempt uniqueness (`uq_enrollment_attempt`):** `UNIQUE (student_id, term_id, course_id, sub_type, section)`. The key uses canonical `course_id`, so a re-export under an alias updates the existing attempt instead of inserting a duplicate.
- **Derived flags:** `trg_enrollment_transfer` (`BEFORE INSERT OR UPDATE OF grade, is_transfer`) keeps `is_transfer = (grade = 'TR')`. `is_in_progress` is a stored generated column `(grade IS NULL)`.
- **Official versus computed figures:** `credits` is the attempted credit value. `credits_earned` and `quality_points` are nullable **official** values from the transcript; when present they override the values computed in `v_transcript`.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `enrollment_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `bigint` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `term_id` | `text` | `NOT NULL` | — | `REFERENCES terms(term_id)` |
| `course_id` | `bigint` | `NOT NULL` | — | `REFERENCES courses(course_id)` |
| `course_code` | `text` | `NOT NULL` | — | `REFERENCES course_codes(code)`; the code as printed on the transcript |
| `sub_type` | `text` | `NOT NULL` | — | `CHECK (sub_type IN ('LECT', 'TUT', 'LAB', 'PRAC', 'PROJ'))`; no default |
| `section` | `text` | `NOT NULL` | — | Section identifier; no default |
| `curriculum` | `text` | `NULL` | `NULL` | Curriculum as printed on the transcript row |
| `department` | `text` | `NULL` | `NULL` | Department as printed on the transcript row |
| `credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (credits >= 0)` |
| `grade` | `text` | `NULL` | `NULL` | `REFERENCES grade_scale(grade)` |
| `is_in_progress` | `boolean` | `NOT NULL` | `(grade IS NULL)` | `GENERATED ALWAYS AS (grade IS NULL) STORED` |
| `credits_earned` | `numeric(5,2)` | `NULL` | `NULL` | `CHECK (credits_earned IS NULL OR credits_earned >= 0)`; official override |
| `quality_points` | `numeric(6,2)` | `NULL` | `NULL` | `CHECK (quality_points IS NULL OR quality_points >= 0)`; official override |
| `is_transfer` | `boolean` | `NOT NULL` | `FALSE` | Kept in sync with `grade = 'TR'` by trigger |

#### `test_scores`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `test_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `bigint` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `test_name` | `text` | `NOT NULL` | — | Placement or standardized exam name |
| `test_date` | `date` | `NULL` | `NULL` | Parsed test date |
| `score` | `numeric(5,2)` | `NULL` | `NULL` | `CHECK (score IS NULL OR score >= 0)` |

#### `term_summaries`

Official per-term figures from a transcript, one row per `(student_id, term_id)`. `PRIMARY KEY (student_id, term_id)`, with `student_id REFERENCES students(student_id) ON DELETE CASCADE` and `term_id REFERENCES terms(term_id)`.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `student_id` | `bigint` | `NOT NULL` | — | Part of the composite PK |
| `term_id` | `text` | `NOT NULL` | — | Part of the composite PK |
| `attempted_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `earned_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `total_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `gpa_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `transfer_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `quality_points` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `term_gpa` | `numeric(4,2)` | `NULL` | `NULL` | `CHECK (term_gpa IS NULL OR term_gpa >= 0)` |
| `cum_attempted_credits` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_earned_credits` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_total_credits` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_gpa_credits` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_transfer_credits` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_quality_points` | `numeric(8,2)` | `NOT NULL` | `0` | `CHECK (>= 0)` |
| `cum_gpa` | `numeric(4,2)` | `NULL` | `NULL` | `CHECK (cum_gpa IS NULL OR cum_gpa >= 0)` |

### Repeatable Views (`R002_views.sql`)

#### Attempt and component model

- `v_transcript` exposes one row per enrollment row. It joins `enrollments`, `terms`, `courses`, and `grade_scale`, and derives `grade_points`, `quality_points`, `credits_earned`, `is_transfer`, `superseded_at`, `is_latest_attempt`, and `counts_for_gpa`.
- Repeat replacement is per **`(student_id, course_id, sub_type)`**. A later GPA-counting attempt of the same component supersedes earlier attempts of that component. Different components (`LECT`, `LAB`, `TUT`, `PRAC`, `PROJ`) do **not** supersede one another, even in the same term. A later component-only retake therefore replaces only that component and leaves the other components in place.
- Attempts are ordered by `(term_order, enrollment_id)`. Two sections of the same component in the **same term** replace each other, so only the later section counts in cumulative figures.
- `W`, `WP`, `I`, `INC`, `P`, `TR`, and rows without a grade never supersede an earlier attempt (`counts_in_gpa = FALSE`). Withdrawing from a retake therefore leaves the earlier grade in place.
- A superseded row remains visible in `v_transcript`; its `superseded_at` is the `term_order` of the next GPA-counting attempt of the same component, and `is_latest_attempt = FALSE`.

#### `v_transcript`

| Column | Type | Notes |
| --- | --- | --- |
| `enrollment_id` | `bigint` | Source enrollment row |
| `student_id` | `bigint` | Student identifier |
| `term_id` | `text` | Term identifier |
| `academic_year` | `text` | Term academic year label |
| `season` | `text` | `FALL`, `SPRG`, or `SUMMER` |
| `term_order` | `integer` | Chronological sort key |
| `course_id` | `bigint` | Canonical course identity |
| `course_code` | `text` | Code as printed on the transcript |
| `course_title` | `text` | `courses.title` |
| `sub_type` | `text` | Component type |
| `section` | `text` | Section identifier |
| `grade` | `text` | Grade, or `NULL` while in progress |
| `credits` | `numeric` | Attempted credits from the enrollment |
| `is_in_progress` | `boolean` | Generated from `grade IS NULL` |
| `grade_points` | `numeric` | `grade_scale.quality_points`; `NULL` when the grade has no points |
| `counts_in_gpa` | `boolean` | `COALESCE(grade_scale.counts_in_gpa, FALSE)` |
| `is_passing` | `boolean` | `COALESCE(grade_scale.is_passing, FALSE)` |
| `quality_points` | `numeric` | Official `enrollments.quality_points` when present; otherwise `credits * grade_points` for GPA-counting grades, else `0` |
| `credits_earned` | `numeric` | Official `enrollments.credits_earned` when present; otherwise `credits` for passing grades, else `0` |
| `is_transfer` | `boolean` | `enrollments.is_transfer OR grade = 'TR'` |
| `superseded_at` | `integer` | `term_order` of the next GPA-counting attempt of the same `(student_id, course_id, sub_type)`, or `NULL` if none |
| `is_latest_attempt` | `boolean` | `superseded_at IS NULL` |
| `counts_for_gpa` | `boolean` | `counts_in_gpa AND superseded_at IS NULL` |

#### `v_term_gpa`

| Column | Type | Notes |
| --- | --- | --- |
| `student_id` | `bigint` | Student identifier |
| `term_id` | `text` | Term identifier |
| `attempted` | `numeric` | Term attempted credits, excluding transfer rows |
| `earned` | `numeric` | Term earned credits for attempts not superseded as of the term |
| `gpa_credits` | `numeric` | Term GPA credits for GPA-counting attempts not superseded as of the term |
| `qp` | `numeric` | Term quality points for the same attempts |
| `transfer` | `numeric` | Term transfer credits earned |
| `term_gpa` | `numeric` | `round(qp / gpa_credits, 2)`, or `NULL` when `gpa_credits = 0` |
| `cum_attempted` | `numeric` | Cumulative attempted credits through the term, counting every non-transfer attempt |
| `cum_earned` | `numeric` | Cumulative earned credits through the term, excluding attempts already superseded as of the term |
| `cum_gpa_credits` | `numeric` | Cumulative GPA credits under the same as-of supersession rule |
| `cum_qp` | `numeric` | Cumulative quality points under the same as-of supersession rule |
| `cum_transfer` | `numeric` | Cumulative transfer credits earned through the term |
| `cum_gpa` | `numeric` | `round(cum_qp / cum_gpa_credits, 2)`, or `NULL` when `cum_gpa_credits = 0` |

The cumulative columns include every transcript row whose `term_order` is less than or equal to the current term, and exclude a superseded attempt once the current term reaches its `superseded_at` term. Term figures apply the same rule within the term.

#### `v_completed_courses`

| Column | Type | Notes |
| --- | --- | --- |
| `student_id` | `bigint` | Student identifier |
| `course_id` | `bigint` | Canonical course identity |
| `course_code` | `text` | Code of the selected passing attempt |
| `grade` | `text` | Selected passing grade |
| `grade_points` | `numeric` | Grade points of the selected attempt; `NULL` for `P`/`TR` |
| `term_id` | `text` | Term of the selected attempt |
| `course_credits` | `numeric` | Sum of the best passing component credit value per `sub_type` across attempts |

- Returns one row per `(student_id, course_id)` that has a passing component.
- If a course has **any credit-bearing component**, only a credit-bearing pass can complete it. A passing 0-credit tutorial or lab therefore cannot complete a course whose lecture was failed or withdrawn.
- A lab/tutorial-only course with no credit-bearing component is still reported as completed with `course_credits = 0`.
- `grade`, `grade_points`, `course_code`, and `term_id` come from the chosen passing attempt: highest `grade_points` first (`NULLS LAST`), then latest `term_order`, then latest `enrollment_id`. A letter grade therefore wins over `P`/`TR`.
- `course_credits` takes the best passing row of each `sub_type` across all attempts (highest `grade_points`, then latest term, then latest enrollment) and sums those component values. This keeps a lecture passed in one term and a lab retaken later at the full course total, while two sections of the same component still count once.
- The view is the `completed` input for `app.services.prereq_eligibility` and the degree audit.

### Student Record Indexes

| Index | Table | Columns / predicate | Purpose |
| --- | --- | --- | --- |
| `idx_enroll_student` | `enrollments` | `(student_id)` | Per-student transcript lookups and `ON DELETE CASCADE` |
| `idx_enroll_student_term` | `enrollments` | `(student_id, term_id)` | Per-student per-term queries |
| `idx_enroll_term` | `enrollments` | `(term_id)` | Term-level aggregations |
| `idx_enroll_course` | `enrollments` | `(course_code)` | Course-history and alias lookups |
| `idx_enroll_course_id` | `enrollments` | `(course_id)` | Canonical course lookups |
| `idx_enroll_student_course` | `enrollments` | `(student_id, course_id)` | Repeat-attempt windows and prerequisite checks |
| `idx_test_scores_student` | `test_scores` | `(student_id)` | Per-student test lookups and `ON DELETE CASCADE` |
| `term_summaries_pkey` | `term_summaries` | `(student_id, term_id)` | Composite PK index for per-student term summaries |

---

## Chat Persistence Schema (`0006_chat_persistence.sql`)

The chat persistence schema stores platform users, multi-turn conversation sessions, individual message turns (with RAG source citations and generation telemetry), and per-message user feedback. It supports multi-turn conversation memory, the streaming chat endpoint, structured RAG citations, and authenticated user-to-transcript linking.

### Entity-Relationship Diagram

```text
users (1) ────< (0..n) chat_sessions (1) ────< (0..n) chat_messages (1) ──── (0..1) message_feedback
                        [ON DELETE CASCADE]            [ON DELETE CASCADE]           [ON DELETE CASCADE]
```

```mermaid
erDiagram
    users ||--o{ chat_sessions : "owns (ON DELETE CASCADE)"
    chat_sessions ||--o{ chat_messages : "contains (ON DELETE CASCADE)"
    chat_messages ||--o| message_feedback : "rated by (ON DELETE CASCADE)"

    users {
        uuid id PK "DEFAULT gen_random_uuid()"
        text email UK "NOT NULL UNIQUE"
        text role "NOT NULL CHECK (student, faculty, admin)"
        text faculty "NULL"
        timestamptz created_at "NOT NULL DEFAULT now()"
        bigint student_id UK "NULL UNIQUE REFERENCES students (0013)"
    }

    chat_sessions {
        uuid id PK "DEFAULT gen_random_uuid()"
        uuid user_id FK "NOT NULL REFERENCES users(id) ON DELETE CASCADE"
        text domain "NOT NULL CHECK (advising, internships, general)"
        timestamptz created_at "NOT NULL DEFAULT now()"
        timestamptz last_message_at "NOT NULL DEFAULT now()"
    }

    chat_messages {
        uuid id PK "DEFAULT gen_random_uuid()"
        uuid session_id FK "NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE"
        text role "NOT NULL CHECK (user, assistant, system)"
        text content "NOT NULL"
        jsonb citations "NOT NULL DEFAULT '[]'::jsonb"
        text prompt_version "NULL"
        integer token_count "NULL CHECK (>= 0)"
        integer latency_ms "NULL CHECK (>= 0)"
        timestamptz created_at "NOT NULL DEFAULT now()"
    }

    message_feedback {
        uuid message_id PK,FK "REFERENCES chat_messages(id) ON DELETE CASCADE"
        smallint rating "NOT NULL CHECK (-1, 1)"
        text comment "NULL"
        timestamptz created_at "NOT NULL DEFAULT now()"
    }
```

### Chat Table Definitions

#### `users`

Minimal user identity table required for conversation ownership.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `email` | `text` | `NOT NULL` | — | `UNIQUE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('student', 'faculty', 'admin'))` |
| `faculty` | `text` | `NULL` | `NULL` | Optional faculty/school affiliation (e.g. `'ITCS'`) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Account creation timestamp |
| `student_id` | `bigint` | `NULL` | `NULL` | `UNIQUE`, `REFERENCES students(student_id) ON DELETE SET NULL` (`0013`). The student this user is; owns that student's chat sessions. `NULL` for staff, the anonymous chat user and unlinked users. Filled by the demo seed for demo students |

**Future extension:** authentication work will extend this table once the login model is finalized. A `student_id` column is intentionally omitted here; the link to `students(student_id)` will be decided then.

#### `chat_sessions`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `user_id` | `uuid` | `NOT NULL` | — | `REFERENCES users(id) ON DELETE CASCADE` |
| `domain` | `text` | `NOT NULL` | — | `CHECK (domain IN ('advising', 'internships', 'general'))` (parking is paused) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Session creation timestamp |
| `last_message_at` | `timestamptz` | `NOT NULL` | `now()` | Updated by the application when a message is appended; drives sidebar sorting |

#### `chat_messages`

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `session_id` | `uuid` | `NOT NULL` | — | `REFERENCES chat_sessions(id) ON DELETE CASCADE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('user', 'assistant', 'system'))` |
| `content` | `text` | `NOT NULL` | — | Raw UTF-8 message body (Arabic, English, or mixed) |
| `citations` | `jsonb` | `NOT NULL` | `'[]'::jsonb` | Array of citations in the shared `Citation` shape, exactly as streamed (Task 7.8; see [chat_endpoint.md](chat_endpoint.md#citation-schema-shared-task-78)), e.g. `[{"index": 1, "chunk_id": "cs_new_bylaws_25.md#0042", "source_file": "cs_new_bylaws_25.md", "section": "Article 15", "page_numbers": [12], "snippet": "...", "score": 0.87, "language": "en"}]`. Older rows in the `{document, article, page, chunk_id}` shape (demo seed) are converted on read, not migrated |
| `prompt_version` | `text` | `NULL` | `NULL` | Identifier of the system prompt template used |
| `token_count` | `integer` | `NULL` | `NULL` | `CHECK (token_count IS NULL OR token_count >= 0)` |
| `latency_ms` | `integer` | `NULL` | `NULL` | `CHECK (latency_ms IS NULL OR latency_ms >= 0)` |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Turn creation timestamp |

#### `message_feedback`

Stores at most one thumbs-up (`+1`) or thumbs-down (`-1`) rating and optional comment per message.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `message_id` | `uuid` | `NOT NULL` | — | `PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE` |
| `rating` | `smallint` | `NOT NULL` | — | `CHECK (rating IN (-1, 1))` (`-1` = thumbs down, `1` = thumbs up) |
| `comment` | `text` | `NULL` | `NULL` | Optional free-text user feedback |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Feedback submission timestamp |

### Chat Indexes

| Index | Table | Columns | Purpose |
| --- | --- | --- | --- |
| `idx_chat_messages_session_created` | `chat_messages` | `(session_id, created_at)` | Loads a conversation's messages chronologically and indexes the `session_id` foreign key |
| `idx_chat_sessions_user_last_msg` | `chat_sessions` | `(user_id, last_message_at DESC)` | Loads a user's session-history sidebar newest-first and indexes the `user_id` foreign key |
| `message_feedback_pkey` | `message_feedback` | `(message_id)` | Implicit PK index; enforces one feedback row per message and covers the foreign key |
