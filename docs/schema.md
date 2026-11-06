# Database Schema Reference

This document is the canonical reference for the PostgreSQL 16 (`pgvector/pgvector:pg16`) schema managed by `python -m app.db.migrate` (`app.ingestion.store.migrate_database`).

---

## Migration Runner & Rules (`schema_migrations`)

1. **Checksum-Tracked Versioned Migrations (`backend/scripts/migrations/`):**
   - Files must match `NNNN_name.sql` (`^\d{4}_[a-z0-9_]+\.sql$`) with contiguous 4-digit numbers starting at `0001`.
   - Each versioned migration runs **once** inside a database transaction (`pg_advisory_lock(72814019)` prevents concurrent runners) and is recorded in `schema_migrations(filename TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())`.
   - **Rule — Never edit an applied migration:** `pending_migrations` verifies the SHA-256 checksum (normalized for LF/CRLF line endings) of every already-applied file against `schema_migrations`. Editing, deleting, or inserting a file before an already-applied migration raises `MigrationError`. Always add a new numbered migration (`0007_...sql`, etc.) for schema changes.
2. **Repeatable Scripts (`backend/scripts/repeatable/`):**
   - Files matching `R*.sql` (`R001_grade_scale.sql`, `R002_views.sql`) are re-executed in lexical order on every migration run after pending versioned migrations complete. They must be idempotent (`ON CONFLICT DO UPDATE`, `CREATE OR REPLACE VIEW`).

### Migration Chain Overview

| File | Type | Task | Tables / Views / Objects Created |
| --- | --- | --- | --- |
| `schema_migrations` | Bookkeeping | Runner | `schema_migrations(filename, checksum, applied_at)` |
| `0001_campus_knowledge.sql` | Versioned | Task 2.1 / 2.4 | `campus_knowledge` (1024-dim `BAAI/bge-m3` embeddings + HNSW cosine index) |
| `0002_catalog.sql` | Versioned | Task 2.2 / 2.7 | `grade_scale`, `courses`, `course_codes`, `course_relations`, trigger `trg_course_code_primary` |
| `0003_prerequisites.sql` | Versioned | Task 2.7 | `prerequisite_groups`, `course_prerequisites`, `course_prerequisite_conditions` |
| `0004_degree_plans.sql` | Versioned | Task 2.7 | `programs`, `degree_plans`, `degree_requirements`, `degree_requirement_courses`, `degree_requirement_patterns` |
| `0005_student_records.sql` | Versioned | Task 2.12 | `students`, `terms`, `enrollments`, `test_scores`, `term_summaries`, trigger `trg_enrollment_transfer` |
| `0006_chat_persistence.sql` | Versioned | Task 2.6 | `users`, `chat_sessions`, `chat_messages`, `message_feedback` |
| `R001_grade_scale.sql` | Repeatable | Task 2.2 | Seeds standard 4.0 letter grades (`A+`..`F`) and administrative grades (`P`, `NP`, `W`, `WP`, `WF`, `I`, `IP`, `AU`, `TR`, `EX`) |
| `R002_views.sql` | Repeatable | Task 2.12 | Views `v_transcript`, `v_term_gpa`, `v_completed_courses` |

> **Note on User-to-Student Linking:**
> Linking authenticated `users` (`0006_chat_persistence.sql`) to `students(student_id)` (`0005_student_records.sql`) is intentionally deferred to **Task 7.9 (authentication)**.

---

## Catalog, Prerequisites & Degree Plans (`0002`–`0004`)

### Catalog Tables (`0002_catalog.sql`)

- **`grade_scale`:** Maps `grade TEXT PRIMARY KEY` to `quality_points NUMERIC(3,2)`, `counts_in_gpa BOOLEAN NOT NULL`, `credits_earned BOOLEAN NOT NULL`, and `is_passing BOOLEAN NOT NULL`. Seeded by `R001_grade_scale.sql`.
- **`courses`:** Canonical course entities with surrogate key `course_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY`, `canonical_code TEXT NOT NULL UNIQUE`, `title TEXT NOT NULL`, `default_credits NUMERIC(4,2) NOT NULL DEFAULT 3.0`, `sub_type TEXT`, `department TEXT`, `attributes JSONB NOT NULL DEFAULT '{}'::jsonb`, and `is_active BOOLEAN NOT NULL DEFAULT TRUE`.
- **`course_codes`:** Maps every observed string spelling (`code TEXT PRIMARY KEY`, e.g., `'CSCI 205'`, `'CSC 205'`) to `course_id BIGINT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE`, with `kind TEXT NOT NULL DEFAULT 'alias'` (`'canonical'`, `'alias'`, `'old_code'`, `'cross_listed'`) and `is_primary BOOLEAN NOT NULL DEFAULT FALSE`. Trigger `trg_course_code_primary` keeps `courses.canonical_code` synchronized with the partial unique primary row (`uq_course_codes_one_primary`).
- **`course_relations`:** Directed course relationships (`from_course_id`, `to_course_id`, `relation TEXT` in `'equivalent'`, `'cross_listed'`, `'anti_requisite'`, `'mutually_exclusive'`, `'replaces'`).

### Prerequisite Tables (`0003_prerequisites.sql`)

- **`prerequisite_groups`:** DNF (OR-of-ANDs) group numbers (`(course_id, group_no)` PK) for a target `courses(course_id)`.
- **`course_prerequisites`:** Course edges `(course_id, group_no, req_course_id)` requiring `req_course_id` (`relation_type` in `'prerequisite'`, `'corequisite'`, `'concurrent_or_prior'`, optional `min_grade REFERENCES grade_scale(grade)`, `is_waivable`).
- **`course_prerequisite_conditions`:** Non-course conditions (`condition_id BIGINT PK`, `course_id`, `group_no`, `kind` in `'standing'`, `'min_Earned_credits'`, `'program'`, `'major'`, `'placement'`, `'consent'`, `'gpa'`, `'other'`, `operator`, `value`, `raw_text`).

### Degree Plan Tables (`0004_degree_plans.sql`)

- **`programs`:** Academic degrees (`program_code TEXT PRIMARY KEY`, `name`, `degree_type`, `department`, `total_credits`).
- **`degree_plans`:** Cohort-specific degree curriculums (`plan_id BIGINT PK`, `program_code REFERENCES programs`, `academic_year`, `name`, `total_credits`).
- **`degree_requirements`:** Hierarchical requirement buckets (`requirement_id BIGINT PK`, `plan_id REFERENCES degree_plans`, `parent_requirement_id REFERENCES degree_requirements`, `category`, `name`, `min_credits`, `min_courses`, `min_gpa`, `selection_rule`, `display_order`, `notes`).
- **`degree_requirement_courses`:** Explicit courses inside a requirement bucket (`(requirement_id, course_id)` PK, `is_mandatory`, `placement_gated`, `alternative_group`, `notes`).
- **`degree_requirement_patterns`:** Wildcard/attribute rules matching courses into a bucket (`pattern_id BIGINT PK`, `requirement_id`, `code_prefix`, `min_level`, `max_level`, `department`, `attribute_key`, `attribute_val`, `exclude_codes`).

---

## Student Records & Views (`0005_student_records.sql`, `R002_views.sql`)

The student records schema stores student academic profiles, academic calendar terms, course enrollments, placement/standardized test scores, and denormalized term summaries, alongside repeatable views (`v_transcript`, `v_term_gpa`, and `v_completed_courses`) for transcript rendering, repeat-attempt replacement, GPA calculation, and prerequisite/degree-audit evaluation.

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
        text program_code FK "NULL REFERENCES programs(program_code)"
        bigint plan_id FK "NULL REFERENCES degree_plans(plan_id)"
        text program "NULL"
        text major "NULL"
        text degree_awarded "NULL"
    }

    terms {
        text term_id PK "e.g. 2023FALL"
        integer academic_year "NOT NULL"
        text season "NOT NULL CHECK (FALL, SPRG, SUMMER)"
        integer term_order UK "NOT NULL UNIQUE"
    }

    enrollments {
        bigint enrollment_id PK "GENERATED ALWAYS AS IDENTITY"
        bigint student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text term_id FK "NOT NULL REFERENCES terms(term_id)"
        bigint course_id FK "NOT NULL REFERENCES courses(course_id)"
        text course_code FK "NOT NULL REFERENCES course_codes(code)"
        text sub_type "NOT NULL DEFAULT LECT"
        text section "NOT NULL DEFAULT ''"
        text title_override "NULL"
        numeric credits "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric credits_earned "NULL CHECK (>= 0)"
        text grade FK "NULL REFERENCES grade_scale(grade)"
        numeric quality_points "NULL CHECK (>= 0)"
        boolean is_transfer "NOT NULL DEFAULT FALSE (trg_enrollment_transfer)"
        boolean is_in_progress "GENERATED ALWAYS AS (grade IS NULL) STORED"
    }

    test_scores {
        bigint test_id PK "GENERATED ALWAYS AS IDENTITY"
        bigint student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text test_name "NOT NULL"
        date test_date "NULL"
        numeric score "NULL CHECK (>= 0)"
        text raw_Date "NULL"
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

#### 1. `students`
| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `student_id` | `bigint` | `NOT NULL` | — | `PRIMARY KEY` |
| `full_name` | `text` | `NULL` | `NULL` | Optional student name (anonymized exports may omit) |
| `previous_school` | `text` | `NULL` | `NULL` | High school or transfer institution |
| `program_code` | `text` | `NULL` | `NULL` | `REFERENCES programs(program_code)` |
| `plan_id` | `bigint` | `NULL` | `NULL` | `REFERENCES degree_plans(plan_id)` |
| `program` | `text` | `NULL` | `NULL` | Raw program string from transcript export |
| `major` | `text` | `NULL` | `NULL` | Raw major string from transcript export |
| `degree_awarded` | `text` | `NULL` | `NULL` | Conferred degree title (`NULL` until graduation) |

#### 2. `terms`
| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `term_id` | `text` | `NOT NULL` | — | `PRIMARY KEY` (e.g., `'2023FALL'`, `'2023SPRG'`) |
| `academic_year` | `integer` | `NOT NULL` | — | Starting year of the academic year (e.g., `2023`) |
| `season` | `text` | `NOT NULL` | — | `CHECK (season IN ('FALL', 'SPRG', 'SUMMER'))` |
| `term_order` | `integer` | `NOT NULL` | — | `UNIQUE` ascending chronological sort key |

#### 3. `enrollments`
- **Attempt Uniqueness (`uq_enrollment_attempt`):** `UNIQUE (student_id, term_id, course_id, sub_type, section)` keys on canonical `course_id` (so re-exports under an alias resolve to the same course) while allowing multi-component courses (`LECT`, `TUT`, `LAB`), same-term multi-section attempts, and cross-term retakes.
- **Derived Transfer & In-Progress Flags:** `trg_enrollment_transfer` keeps `is_transfer = (COALESCE(grade, '') = 'TR')`, and `is_in_progress` is a stored generated column `(grade IS NULL)`.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `enrollment_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `bigint` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `term_id` | `text` | `NOT NULL` | — | `REFERENCES terms(term_id)` |
| `course_id` | `bigint` | `NOT NULL` | — | `REFERENCES courses(course_id)` |
| `course_code` | `text` | `NOT NULL` | — | `REFERENCES course_codes(code)` (code as printed on transcript) |
| `sub_type` | `text` | `NOT NULL` | `'LECT'` | Component type (`'LECT'`, `'TUT'`, `'LAB'`, etc.) |
| `section` | `text` | `NOT NULL` | `''` | Section identifier |
| `title_override` | `text` | `NULL` | `NULL` | Topic-course title override |
| `credits` | `numeric(4,2)` | `NOT NULL` | `0` | `CHECK (credits >= 0)` |
| `credits_earned` | `numeric(4,2)` | `NULL` | `NULL` | `CHECK (credits_earned IS NULL OR credits_earned >= 0)` |
| `grade` | `text` | `NULL` | `NULL` | `REFERENCES grade_scale(grade)` |
| `quality_points` | `numeric(6,2)` | `NULL` | `NULL` | `CHECK (quality_points IS NULL OR quality_points >= 0)` |
| `is_transfer` | `boolean` | `NOT NULL` | `FALSE` | Synchronized with `grade = 'TR'` via trigger |
| `is_in_progress` | `boolean` | `NOT NULL` | `(grade IS NULL)` | `GENERATED ALWAYS AS (grade IS NULL) STORED` |

#### 4. `test_scores`
| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `test_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `bigint` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `test_name` | `text` | `NOT NULL` | — | Name of the placement/standardized exam |
| `test_date` | `date` | `NULL` | `NULL` | Parsed date administered |
| `score` | `numeric(6,2)` | `NULL` | `NULL` | `CHECK (score IS NULL OR score >= 0)` |
| `raw_date` | `text` | `NULL` | `NULL` | Original date string from spreadsheet |

#### 5. `term_summaries`
Composite primary key `PRIMARY KEY (student_id, term_id)` with `ON DELETE CASCADE` to `students` and non-negative `CHECK` constraints on all 14 credit, quality-point, and GPA columns.

### Repeatable Views (`R002_views.sql`)

| View Name | Purpose & Exposed Columns |
| --- | --- |
| `v_transcript` | Joins `enrollments`, `terms`, `courses`, and `grade_scale` to compute per-attempt `credits_attempted`, `credits_earned`, `quality_points`, `superseded_at` (the earliest `term_order` of a later graded attempt of the same `(student_id, course_id, sub_type)`), and `counts_for_gpa` (`counts_in_gpa AND NOT is_transfer AND superseded_at IS NULL`). Exposes `student_id` and `term_order` with no internal `ORDER BY`. |
| `v_term_gpa` | Evaluates both term and cumulative credit totals (`attempted`, `earned`, `gpa_credits`, `qp`, `transfer`, `term_gpa`, `cum_attempted`, `cum_earned`, `cum_gpa_credits`, `cum_qp`, `cum_transfer`, `cum_gpa`) as of each term `T`, replacing earlier attempts only when `superseded_at <= T.term_order` and excluding non-GPA and transfer grades from `gpa_credits` and `qp`. |
| `v_completed_courses` | Returns one row per `(student_id, course_id)` passed (`is_passing = TRUE`), reporting the latest passing grade alongside summed `course_credits` across passing components (`LECT` + `LAB` + `TUT`). Feeds `prereq_eligibility.py` and `degree_audit.py`. |

### Student Record Indexes

| Index Name | Table | Columns | Query Served & Justification |
| --- | --- | --- | --- |
| `idx_enroll_student` | `enrollments` | `(student_id)` | Per-student transcript lookups and `ON DELETE CASCADE`. |
| `idx_enroll_student_term` | `enrollments` | `(student_id, term_id)` | Per-student per-term enrollment queries (`WHERE student_id = $1 AND term_id = $2`). |
| `idx_enroll_student_course` | `enrollments` | `(student_id, course_id)` | Repeat-attempt window functions and prerequisite checks. |
| `idx_enroll_course` | `enrollments` | `(course_code)` | Course-history and alias lookups (`WHERE course_code = $1`). |
| `idx_enroll_term` | `enrollments` | `(term_id)` | Term-level enrollment aggregations. |
| `idx_test_scores_student` | `test_scores` | `(student_id)` | Per-student test score lookups and `ON DELETE CASCADE`. |
| `term_summaries_pkey` | `term_summaries` | `(student_id, term_id)` | Composite PK index serving per-student term summary queries and `ON DELETE CASCADE`. |

---

## Chat Persistence Schema (`0006_chat_persistence.sql`)

The chat persistence schema stores platform users, multi-turn conversation sessions, individual message turns (with RAG source citations and generation telemetry), and per-message user feedback. It unblocks:
- **Task 3.5:** Multi-turn conversation memory
- **Task 7.2:** Streaming chat endpoint
- **Task 7.8:** Structured RAG citations
- **Task 7.9:** Authentication and user-to-transcript linking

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

#### 1. `users`
Minimal user identity table required for conversation ownership.
- **Future Extension (Task 7.9):** Authentication will extend this table once the login model is finalized. A `student_id` column is intentionally omitted here; the link to `students(student_id)` in `0005_student_records.sql` will be decided in Task 7.9.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `email` | `text` | `NOT NULL` | — | `UNIQUE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('student', 'faculty', 'admin'))` |
| `faculty` | `text` | `NULL` | `NULL` | Optional faculty/school affiliation (e.g., `'ITCS'`) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Account creation timestamp |

#### 2. `chat_sessions`
Groups messages into a single conversation thread under a user and domain.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `user_id` | `uuid` | `NOT NULL` | — | `REFERENCES users(id) ON DELETE CASCADE` |
| `domain` | `text` | `NOT NULL` | — | `CHECK (domain IN ('advising', 'internships', 'general'))` (parking is paused) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Session creation timestamp |
| `last_message_at` | `timestamptz` | `NOT NULL` | `now()` | Updated when a new message is appended; drives sidebar sorting |

#### 3. `chat_messages`
Stores each turn (`user`, `assistant`, or `system`) in a conversation session.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `session_id` | `uuid` | `NOT NULL` | — | `REFERENCES chat_sessions(id) ON DELETE CASCADE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('user', 'assistant', 'system'))` |
| `content` | `text` | `NOT NULL` | — | Raw UTF-8 message body (Arabic/English/mixed) |
| `citations` | `jsonb` | `NOT NULL` | `'[]'::jsonb` | JSON array of RAG source citations (`[{"chunk_id": "...", "source_file": "...", "score": 0.87}]`) |
| `prompt_version` | `text` | `NULL` | `NULL` | Identifier of the system prompt template used |
| `token_count` | `integer` | `NULL` | `NULL` | `CHECK (token_count IS NULL OR token_count >= 0)` |
| `latency_ms` | `integer` | `NULL` | `NULL` | `CHECK (latency_ms IS NULL OR latency_ms >= 0)` |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Turn creation timestamp |

#### 4. `message_feedback`
Stores at most one thumbs-up (`+1`) or thumbs-down (`-1`) rating and optional comment per message.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `message_id` | `uuid` | `NOT NULL` | — | `PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE` |
| `rating` | `smallint` | `NOT NULL` | — | `CHECK (rating IN (-1, 1))` (`-1` = thumbs down, `1` = thumbs up) |
| `comment` | `text` | `NULL` | `NULL` | Optional free-text user feedback |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Feedback submission timestamp |

### Chat Indexes

| Index Name | Table | Columns | Query Served & Justification |
| --- | --- | --- | --- |
| `idx_chat_messages_session_created` | `chat_messages` | `(session_id, created_at)` | Loads a conversation's messages in chronological order (`WHERE session_id = $1 ORDER BY created_at ASC`) for multi-turn memory (Task 3.5) and chat UI rendering (Task 7.2). Also indexes the `session_id` FK for `ON DELETE CASCADE`. |
| `idx_chat_sessions_user_last_msg` | `chat_sessions` | `(user_id, last_message_at DESC)` | Loads a user's session-history sidebar ordered newest-first (`WHERE user_id = $1 ORDER BY last_message_at DESC`). Also indexes the `user_id` FK for `ON DELETE CASCADE`. |
| `message_feedback_pkey` | `message_feedback` | `(message_id)` | Implicit PK B-tree index; enforces 1:0..1 feedback per message and covers the `message_id` FK for `ON DELETE CASCADE`. |
