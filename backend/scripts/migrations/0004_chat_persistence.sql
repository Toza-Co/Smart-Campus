-- =============================================================================
-- 0004_chat_persistence: users, chat_sessions, chat_messages, message_feedback
--
-- PURPOSE
--   Task 2.6 - Chat persistence schema (the conversation half of the original
--   Task 2.2 database design). Stores platform users, multi-turn conversation
--   sessions, individual user/assistant/system messages with RAG citations and
--   telemetry, and per-message thumbs-up / thumbs-down user feedback.
--
-- DOWNSTREAM DEPENDENCIES
--   * Task 3.5 (Multi-turn conversation memory) reads recent messages per
--     session ordered by created_at.
--   * Task 7.2 (Streaming chat endpoint) creates sessions, inserts user and
--     assistant messages, and updates chat_sessions.last_message_at.
--   * Task 7.8 (Citation formatting) populates chat_messages.citations JSONB.
--   * Task 7.9 (Authentication) extends the users table with login credentials
--     and links users to transcript records.
--
-- HOW IT RUNS
--   Executed by app.ingestion.store.apply_migration (and psql in manual runs).
--   Every statement is idempotent (CREATE TABLE IF NOT EXISTS, CREATE INDEX IF
--   NOT EXISTS, COMMENT ON). Note: store._split_statements splits on every
--   semicolon, so comments and string literals must never contain semicolons.
--
-- RELATIONSHIPS
--   users 1--n chat_sessions 1--n chat_messages 1--0..1 message_feedback
--   All parent-to-child foreign keys use ON DELETE CASCADE.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. users
--    Minimal identity table required so chat_sessions can reference a user_id.
--    NOTE: Authentication (Task 7.9) will extend this table later once the
--    login model is finalized. Do NOT add a student_id column here because the
--    link between users and academic transcript data is decided in Task 7.9,
--    and transcript schema reconciliation happens in Task 2.12.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(), -- internal surrogate key
    email      TEXT        NOT NULL UNIQUE,                       -- unique login/contact email
    -- Allowed roles: 'student', 'faculty', 'admin'. Update this CHECK constraint
    -- if new campus roles (e.g. 'advisor') are introduced in Task 7.9.
    role       TEXT        NOT NULL CHECK (role IN ('student', 'faculty', 'admin')),
    faculty    TEXT        NULL,                                  -- optional faculty/school name (e.g. 'ITCS')
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()                 -- account creation timestamp (UTC)
);

COMMENT ON TABLE users IS
    'Minimal user identity table for chat ownership (extended by Task 7.9 authentication)';
COMMENT ON COLUMN users.id IS
    'Primary UUID identifier generated via gen_random_uuid()';
COMMENT ON COLUMN users.email IS
    'Unique institutional or user email address';
COMMENT ON COLUMN users.role IS
    'User role restricted to student, faculty, or admin';
COMMENT ON COLUMN users.faculty IS
    'Optional university faculty or school affiliation';

-- -----------------------------------------------------------------------------
-- 2. chat_sessions
--    Groups a multi-turn conversation belonging to a single user and routes it
--    to the target RAG pipeline (domain). Deleting a user cascades and deletes
--    all of their chat sessions.
--    NOTE: last_message_at is NOT updated by a database trigger. The backend
--    application (Task 7.2) updates last_message_at explicitly when storing a
--    new message in the session.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_sessions (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- Pipeline domain: 'advising' (academic advising RAG), 'internships'
    -- (career/internship RAG), or 'general' (general campus queries).
    -- Parking is paused and intentionally excluded from this allowed set.
    domain          TEXT        NOT NULL CHECK (domain IN ('advising', 'internships', 'general')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Updated by the application (Task 7.2) whenever a message is appended
    last_message_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE chat_sessions IS
    'Multi-turn conversation sessions owned by a user and scoped to a RAG domain';
COMMENT ON COLUMN chat_sessions.user_id IS
    'Owner of the session (references users.id with ON DELETE CASCADE)';
COMMENT ON COLUMN chat_sessions.domain IS
    'Target assistant pipeline: advising, internships, or general (parking is paused)';
COMMENT ON COLUMN chat_sessions.last_message_at IS
    'Timestamp of the latest message in the session, updated by the application in Task 7.2 (no trigger)';

-- -----------------------------------------------------------------------------
-- 3. chat_messages
--    Stores individual turns (user prompts, assistant responses, or system
--    messages) within a chat session, along with structured RAG citations and
--    LLM telemetry (prompt_version, token_count, latency_ms).
--    Deleting a session cascades and deletes all of its messages.
--
--    Expected shape of the citations JSONB array (populated by Task 7.8):
--    [
--      {
--        "document": "cs_new_bylaws_25.md",
--        "article":  "Article 15",
--        "page":     12,
--        "chunk_id": "cs_new_bylaws_25.md#0042"
--      }
--    ]
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_messages (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id     UUID        NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    -- Author role of the message turn within the conversation
    role           TEXT        NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content        TEXT        NOT NULL,                                          -- raw message text
    citations      JSONB       NOT NULL DEFAULT '[]'::jsonb,                      -- array of source citation objects (Task 7.8)
    prompt_version TEXT        NULL,                                              -- identifier of the system prompt template used
    token_count    INTEGER     NULL CHECK (token_count IS NULL OR token_count >= 0), -- non-negative token usage count
    latency_ms     INTEGER     NULL CHECK (latency_ms IS NULL OR latency_ms >= 0),   -- non-negative generation latency in milliseconds
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE chat_messages IS
    'Individual user, assistant, and system messages within a chat session';
COMMENT ON COLUMN chat_messages.session_id IS
    'Parent chat session (references chat_sessions.id with ON DELETE CASCADE)';
COMMENT ON COLUMN chat_messages.role IS
    'Speaker role: user, assistant, or system';
COMMENT ON COLUMN chat_messages.citations IS
    'JSONB array of RAG source citations with keys document, article, page, and chunk_id (Task 7.8)';
COMMENT ON COLUMN chat_messages.prompt_version IS
    'Optional version tag of the prompt template used to generate an assistant response';
COMMENT ON COLUMN chat_messages.token_count IS
    'Optional non-negative token count consumed by this message turn';
COMMENT ON COLUMN chat_messages.latency_ms IS
    'Optional non-negative end-to-end generation latency in milliseconds';

-- -----------------------------------------------------------------------------
-- 4. message_feedback
--    Stores at most one thumbs-up (+1) or thumbs-down (-1) rating and optional
--    free-text comment per message. message_id is both the PRIMARY KEY and the
--    FOREIGN KEY to chat_messages(id) ON DELETE CASCADE, enforcing the 1-to-0..1
--    cardinality and automatically cleaning up feedback when a message or its
--    parent session is deleted.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS message_feedback (
    message_id UUID        PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE,
    -- Rating values: -1 = thumbs down, 1 = thumbs up
    rating     SMALLINT    NOT NULL CHECK (rating IN (-1, 1)),
    comment    TEXT        NULL,                        -- optional user explanation
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE message_feedback IS
    'One-per-message user feedback (thumbs up/down and optional comment)';
COMMENT ON COLUMN message_feedback.message_id IS
    'Primary key and foreign key to chat_messages.id (ON DELETE CASCADE), enforcing at most one feedback row per message';
COMMENT ON COLUMN message_feedback.rating IS
    'Thumbs rating restricted to -1 (thumbs down) or 1 (thumbs up)';

-- -----------------------------------------------------------------------------
-- Indexes
--   Note on foreign-key coverage:
--   * chat_sessions(user_id) is the leading column of idx_chat_sessions_user_last_msg.
--   * chat_messages(session_id) is the leading column of idx_chat_messages_session_created.
--   * message_feedback(message_id) is covered by message_feedback_pkey.
--   Therefore no additional single-column foreign-key indexes are needed.
-- -----------------------------------------------------------------------------

-- Serves loading all messages of a conversation in chronological order
-- (SELECT ... FROM chat_messages WHERE session_id = $1 ORDER BY created_at ASC)
-- for multi-turn memory (Task 3.5) and chat transcript rendering (Task 7.2).
CREATE INDEX IF NOT EXISTS idx_chat_messages_session_created
    ON chat_messages (session_id, created_at);

-- Serves the user session-history sidebar ordered newest-first
-- (SELECT ... FROM chat_sessions WHERE user_id = $1 ORDER BY last_message_at DESC).
CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_last_msg
    ON chat_sessions (user_id, last_message_at DESC);
