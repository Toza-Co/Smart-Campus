# Database Schema Reference

This document is the canonical reference for the PostgreSQL 16 (`pgvector/pgvector:pg16`) schema in `backend/scripts/migrations/`.

All migration scripts in `backend/scripts/migrations/` are idempotent (`CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, `CREATE OR REPLACE VIEW`) and are applied in lexical order by `app.ingestion.store.apply_migration`.

> **Note on Transcript Schema Reconciliation (Task 2.12):**
> All tables and views from the original SQLite prototype have been ported to PostgreSQL across `0002_academic_core.sql`, `0003_prereq_conditions.sql`, and `0005_transcript.sql` (`students`, `terms`, `enrollments`, `test_scores`, `term_summaries`, `v_transcript`, `v_term_gpa`). Linking authenticated `users` (`0004_chat_persistence.sql`) to `students` (`0005_transcript.sql`) is deferred to **Task 7.9 (authentication)**.

---

## Migration Overview

| Migration File | Task | Tables / Objects Created |
| --- | --- | --- |
| `0001_campus_knowledge.sql` | Task 2.1 / 2.4 | `campus_knowledge` (1024-dim `BAAI/bge-m3` embeddings + HNSW cosine index) |
| `0002_academic_core.sql` | Task 2.2 / 2.7 | `grade_scale`, `courses`, `prerequisite_groups`, `course_prerequisites`, `programs`, `degree_plans`, `degree_requirements`, `degree_requirement_courses`, `degree_requirement_patterns` |
| `0003_prereq_conditions.sql` | Task 2.7 | `course_prerequisite_conditions`, plus `degree_requirements.parent_requirement_id` and `degree_requirement_courses.placement_gated` |
| `0004_chat_persistence.sql` | Task 2.6 | `users`, `chat_sessions`, `chat_messages`, `message_feedback` |
| `0005_transcript.sql` | Task 2.12 | `students`, `terms`, `enrollments`, `test_scores`, `term_summaries`, and views `v_transcript`, `v_term_gpa` |

---

## Chat Persistence Schema (`0004_chat_persistence.sql`)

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

---

### Table Definitions

#### 1. `users`
Minimal user identity table required for conversation ownership.
- **Future Extension (Task 7.9):** Authentication will extend this table once the login model is finalized. A `student_id` column is intentionally omitted here; the link to `students(student_id)` in `0005_transcript.sql` will be decided in Task 7.9.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `email` | `text` | `NOT NULL` | — | `UNIQUE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('student', 'faculty', 'admin'))` |
| `faculty` | `text` | `NULL` | `NULL` | Optional faculty/school affiliation (e.g., `'ITCS'`) |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Account creation timestamp |

#### 2. `chat_sessions`
Groups a multi-turn conversation owned by a user and routes it to the target assistant pipeline (`domain`).
- **Domain Set:** `'advising'`, `'internships'`, `'general'`. Parking is paused and intentionally excluded.
- **`last_message_at` Updates:** There is **no database trigger** on `last_message_at`. The streaming chat endpoint (**Task 7.2**) updates `last_message_at` explicitly when persisting a new message.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `user_id` | `uuid` | `NOT NULL` | — | `REFERENCES users(id) ON DELETE CASCADE` |
| `domain` | `text` | `NOT NULL` | — | `CHECK (domain IN ('advising', 'internships', 'general'))` |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Session creation timestamp |
| `last_message_at` | `timestamptz` | `NOT NULL` | `now()` | Updated by application (Task 7.2) when a message is stored |

#### 3. `chat_messages`
Stores individual conversation turns (`user`, `assistant`, `system`), structured RAG citations, and generation telemetry.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | `NOT NULL` | `gen_random_uuid()` | `PRIMARY KEY` |
| `session_id` | `uuid` | `NOT NULL` | — | `REFERENCES chat_sessions(id) ON DELETE CASCADE` |
| `role` | `text` | `NOT NULL` | — | `CHECK (role IN ('user', 'assistant', 'system'))` |
| `content` | `text` | `NOT NULL` | — | Raw message text |
| `citations` | `jsonb` | `NOT NULL` | `'[]'::jsonb` | Array of citation objects populated by Task 7.8 |
| `prompt_version` | `text` | `NULL` | `NULL` | Prompt template identifier |
| `token_count` | `integer` | `NULL` | `NULL` | `CHECK (token_count IS NULL OR token_count >= 0)` |
| `latency_ms` | `integer` | `NULL` | `NULL` | `CHECK (latency_ms IS NULL OR latency_ms >= 0)` |
| `created_at` | `timestamptz` | `NOT NULL` | `now()` | Message creation timestamp |

**Expected `citations` JSONB Shape (Task 7.8):**
```json
[
  {
    "document": "cs_new_bylaws_25.md",
    "article": "Article 15",
    "page": 12,
    "chunk_id": "cs_new_bylaws_25.md#0042"
  }
]
```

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

---

## Transcript Schema (`0005_transcript.sql`)

The transcript schema stores student academic profiles, academic calendar terms, course enrollments, placement/standardized test scores, and denormalized term summaries, alongside views (`v_transcript` and `v_term_gpa`) for transcript rendering and GPA calculation.
- **Reused Tables from `0002_academic_core.sql`:** `courses` (`course_code`, `title`, `sub_type`, `default_credits`) and `grade_scale` (`grade`, `quality_points`, `counts_in_gpa`) are referenced directly rather than recreated.
- **Deferred Link to `users` (Task 7.9):** `students` is intentionally kept separate from `users` until Task 7.9 defines the authentication and account-binding model.

### Entity-Relationship Diagram

```text
students (1) ────< (0..n) enrollments    >──── (1) terms
   │      │        [ON DELETE CASCADE]   >──── (1) courses (0002)
   │      │                              >──── (0..1) grade_scale (0002)
   │      └──────< (0..n) term_summaries >──── (1) terms
   │               [ON DELETE CASCADE]
   └─────────────< (0..n) test_scores
                   [ON DELETE CASCADE]
```

```mermaid
erDiagram
    students ||--o{ enrollments : "enrolls in (ON DELETE CASCADE)"
    students ||--o{ test_scores : "takes (ON DELETE CASCADE)"
    students ||--o{ term_summaries : "summarized by (ON DELETE CASCADE)"
    terms ||--o{ enrollments : "hosts"
    terms ||--o{ term_summaries : "summarizes"
    courses ||--o{ enrollments : "attempted as"
    grade_scale |o--o{ enrollments : "graded with"

    students {
        integer student_id PK
        text full_name "NOT NULL"
        text previous_school "NULL"
        text program "NULL"
        text major "NULL"
        text degree_awarded "NULL"
    }

    terms {
        text term_id PK "e.g. 2023FALL"
        text academic_year "NOT NULL"
        text season "NOT NULL CHECK (Fall, Spring, Summer)"
        integer term_order UK "NOT NULL UNIQUE"
    }

    enrollments {
        bigint enrollment_id PK "GENERATED ALWAYS AS IDENTITY"
        integer student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text term_id FK "NOT NULL REFERENCES terms(term_id)"
        text course_code FK "NOT NULL REFERENCES courses(course_code)"
        text sub_type "NULL CHECK (Lecture, Tutorial)"
        text grade FK "NULL REFERENCES grade_scale(grade)"
        numeric credits_attempted "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric credits_earned "NOT NULL DEFAULT 0 CHECK (>= 0)"
        numeric quality_points "NOT NULL DEFAULT 0 CHECK (>= 0)"
        boolean is_transfer "NOT NULL DEFAULT FALSE"
    }

    test_scores {
        bigint test_id PK "GENERATED ALWAYS AS IDENTITY"
        integer student_id FK "NOT NULL REFERENCES students(student_id) ON DELETE CASCADE"
        text test_name "NOT NULL"
        date test_date "NULL"
        numeric score "NULL CHECK (>= 0)"
    }

    term_summaries {
        integer student_id PK,FK "REFERENCES students(student_id) ON DELETE CASCADE"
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

---

### Table Definitions

#### 1. `students`
Core student profile record for academic transcripts.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `student_id` | `integer` | `NOT NULL` | — | `PRIMARY KEY` |
| `full_name` | `text` | `NOT NULL` | — | Student's full name |
| `previous_school` | `text` | `NULL` | `NULL` | High school or transfer institution |
| `program` | `text` | `NULL` | `NULL` | School or degree program (e.g., `'ITCS'`) |
| `major` | `text` | `NULL` | `NULL` | Declared major or specialization track |
| `degree_awarded` | `text` | `NULL` | `NULL` | Conferred degree title (`NULL` until graduation) |

#### 2. `terms`
Academic calendar terms ordered chronologically by `term_order`.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `term_id` | `text` | `NOT NULL` | — | `PRIMARY KEY` (e.g., `'2023FALL'`) |
| `academic_year` | `text` | `NOT NULL` | — | Academic year span (e.g., `'2023-2024'`) |
| `season` | `text` | `NOT NULL` | — | `CHECK (season IN ('Fall', 'Spring', 'Summer'))` |
| `term_order` | `integer` | `NOT NULL` | — | `UNIQUE` ascending chronological order |

#### 3. `enrollments`
Core transcript fact table recording each course attempt per student and term.
- **Retakes & Uniqueness:** `UNIQUE (student_id, term_id, course_code, sub_type)` prevents duplicate rows for the same course component in the same term, while permitting `Lecture` + `Tutorial` components in the same term and course retakes in later terms (different `term_id`).

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `enrollment_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `integer` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `term_id` | `text` | `NOT NULL` | — | `REFERENCES terms(term_id)` |
| `course_code` | `text` | `NOT NULL` | — | `REFERENCES courses(course_code)` (from `0002_academic_core.sql`) |
| `sub_type` | `text` | `NULL` | `NULL` | `CHECK (sub_type IN ('Lecture', 'Tutorial'))` |
| `grade` | `text` | `NULL` | `NULL` | `REFERENCES grade_scale(grade)` (from `0002_academic_core.sql`) |
| `credits_attempted` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (credits_attempted >= 0)` |
| `credits_earned` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (credits_earned >= 0)` |
| `quality_points` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (quality_points >= 0)` |
| `is_transfer` | `boolean` | `NOT NULL` | `FALSE` | `TRUE` for transfer credit excluded from GPA |

#### 4. `test_scores`
Placement, admission, or standardized test scores associated with a student.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `test_id` | `bigint` | `NOT NULL` | `GENERATED ALWAYS AS IDENTITY` | `PRIMARY KEY` |
| `student_id` | `integer` | `NOT NULL` | — | `REFERENCES students(student_id) ON DELETE CASCADE` |
| `test_name` | `text` | `NOT NULL` | — | Name of the exam |
| `test_date` | `date` | `NULL` | `NULL` | Date administered |
| `score` | `numeric(5,2)` | `NULL` | `NULL` | `CHECK (score IS NULL OR score >= 0)` |

#### 5. `term_summaries`
Denormalized per-student, per-term credit and GPA snapshot.
- **Composite Primary Key:** `PRIMARY KEY (student_id, term_id)` allows multiple students to store a summary row for the same term.

| Column | Type | Null | Default | Constraints & Notes |
| --- | --- | --- | --- | --- |
| `student_id` | `integer` | `NOT NULL` | — | `PRIMARY KEY`, `REFERENCES students(student_id) ON DELETE CASCADE` |
| `term_id` | `text` | `NOT NULL` | — | `PRIMARY KEY`, `REFERENCES terms(term_id)` |
| `attempted_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (attempted_credits >= 0)` |
| `earned_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (earned_credits >= 0)` |
| `total_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (total_credits >= 0)` |
| `gpa_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (gpa_credits >= 0)` |
| `transfer_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (transfer_credits >= 0)` |
| `quality_points` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (quality_points >= 0)` |
| `term_gpa` | `numeric(4,2)` | `NULL` | `NULL` | `CHECK (term_gpa IS NULL OR term_gpa >= 0)` |
| `cum_attempted_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (cum_attempted_credits >= 0)` |
| `cum_earned_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (cum_earned_credits >= 0)` |
| `cum_total_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (cum_total_credits >= 0)` |
| `cum_gpa_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (cum_gpa_credits >= 0)` |
| `cum_transfer_credits` | `numeric(5,2)` | `NOT NULL` | `0` | `CHECK (cum_transfer_credits >= 0)` |
| `cum_quality_points` | `numeric(6,2)` | `NOT NULL` | `0` | `CHECK (cum_quality_points >= 0)` |
| `cum_gpa` | `numeric(4,2)` | `NULL` | `NULL` | `CHECK (cum_gpa IS NULL OR cum_gpa >= 0)` |

---

### Transcript Views

| View Name | Purpose & Exposed Columns |
| --- | --- |
| `v_transcript` | Joins `enrollments`, `terms`, `courses`, and `grade_scale` to expose `student_id`, `term_id`, `academic_year`, `season`, `term_order`, `course_code`, `course_title`, `sub_type`, `grade`, `credits_attempted`, `credits_earned`, `quality_points`, `is_transfer`, `grade_qp_per_credit`, and `counts_in_gpa` without an internal `ORDER BY`. |
| `v_term_gpa` | Aggregates `enrollments` per `(student_id, term_id, term_order)` and computes term and cumulative credit totals and GPAs (`ROUND((...)::numeric, 2)`) over chronological `term_order`, excluding rows where `counts_in_gpa IS NOT TRUE` or `is_transfer IS TRUE` from `gpa_credits` and `qp`. |

### Transcript Indexes

| Index Name | Table | Columns | Query Served & Justification |
| --- | --- | --- | --- |
| `idx_enroll_student_term` | `enrollments` | `(student_id, term_id)` | Serves per-student transcript and per-term enrollment queries (`WHERE student_id = $1 AND term_id = $2` or `WHERE student_id = $1`) and covers the `student_id` FK for `ON DELETE CASCADE`. |
| `idx_enroll_course` | `enrollments` | `(course_code)` | Serves course-history and course-roster lookups (`WHERE course_code = $1`) and covers the `course_code` FK. |
| `idx_enroll_term` | `enrollments` | `(term_id)` | Serves term-level enrollment aggregations (`WHERE term_id = $1`). |
| `idx_test_scores_student` | `test_scores` | `(student_id)` | Serves per-student test score lookups and covers `ON DELETE CASCADE`. |
| `term_summaries_pkey` | `term_summaries` | `(student_id, term_id)` | Implicit composite PK B-tree index; serves per-student term summary lookups and covers `ON DELETE CASCADE` on `student_id`. |
