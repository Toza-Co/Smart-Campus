# Database Schema Reference

This document is the canonical reference for the PostgreSQL 16 (`pgvector/pgvector:pg16`) schema in `backend/scripts/migrations/`.

All migration scripts in `backend/scripts/migrations/` are idempotent (`CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`) and are applied in lexical order by `app.ingestion.store.apply_migration`.

> **Note on Transcript Schema Reconciliation (Task 2.12):**
> The catalog, prerequisite, and degree-requirement tables from the original SQLite prototype (`backend/scripts/schema.sql`) have been ported to PostgreSQL in `0002_academic_core.sql` and `0003_prereq_conditions.sql`. The student transcript tables (`students`, `terms`, `enrollments`, `test_scores`, `term_summaries`) remain in `backend/scripts/schema.sql` for now and will be reconciled into PostgreSQL in **Task 2.12**. Linking authenticated users to student transcript records is deferred to **Task 7.9**.

---

## Migration Overview

| Migration File | Task | Tables / Objects Created |
| --- | --- | --- |
| `0001_campus_knowledge.sql` | Task 2.1 / 2.4 | `campus_knowledge` (1024-dim `BAAI/bge-m3` embeddings + HNSW cosine index) |
| `0002_academic_core.sql` | Task 2.2 / 2.7 | `grade_scale`, `courses`, `prerequisite_groups`, `course_prerequisites`, `programs`, `degree_plans`, `degree_requirements`, `degree_requirement_courses`, `degree_requirement_patterns` |
| `0003_prereq_conditions.sql` | Task 2.7 | `course_prerequisite_conditions`, plus `degree_requirements.parent_requirement_id` and `degree_requirement_courses.placement_gated` |
| `0004_chat_persistence.sql` | Task 2.6 | `users`, `chat_sessions`, `chat_messages`, `message_feedback` |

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
- **Future Extension (Task 7.9):** Authentication will extend this table once the login model is finalized. A `student_id` column is intentionally omitted here; the link to academic transcript data will be decided in Task 7.9 and reconciled with the transcript schema in Task 2.12.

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

---

### Indexes

| Index Name | Table | Columns | Query Served & Justification |
| --- | --- | --- | --- |
| `idx_chat_messages_session_created` | `chat_messages` | `(session_id, created_at)` | Loads a conversation's messages in chronological order (`WHERE session_id = $1 ORDER BY created_at ASC`) for multi-turn memory (Task 3.5) and chat UI rendering (Task 7.2). Also indexes the `session_id` FK for `ON DELETE CASCADE`. |
| `idx_chat_sessions_user_last_msg` | `chat_sessions` | `(user_id, last_message_at DESC)` | Loads a user's session-history sidebar ordered newest-first (`WHERE user_id = $1 ORDER BY last_message_at DESC`). Also indexes the `user_id` FK for `ON DELETE CASCADE`. |
| `message_feedback_pkey` | `message_feedback` | `(message_id)` | Implicit PK B-tree index; enforces 1:0..1 feedback per message and covers the `message_id` FK for `ON DELETE CASCADE`. |
