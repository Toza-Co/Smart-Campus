-- =============================================================================
-- Smart Campus - link a platform user to a student record (Task 7.8)
--
-- users.student_id
--   The student (students.student_id) this user account belongs to, so chat
--   sessions can be owned by the logged-in student. Until Task 7.9 adds real
--   authentication, AUTH_MODE=dev identifies the student with the
--   X-Student-Id header and this column maps it to users.id.
--
--   NULL for staff, the anonymous chat user and any user not yet linked.
--   UNIQUE: one user account per student. ON DELETE SET NULL keeps the user
--   (and their chat history) if the student record is removed.
--
--   0006_chat_persistence.sql deferred this link to Task 7.9; Task 7.8 needs
--   it now for session ownership. Task 7.9 may keep or replace it.
-- =============================================================================

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS student_id BIGINT NULL UNIQUE
        REFERENCES students(student_id) ON DELETE SET NULL;

COMMENT ON COLUMN users.student_id IS
    'Student record this user belongs to (NULL for staff and unlinked users); used for chat session ownership';
