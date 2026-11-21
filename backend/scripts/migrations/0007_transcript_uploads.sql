-- 0007_transcript_uploads: async transcript PDF upload job tracking (Task 7.3)
--
-- Tracks background transcript upload jobs per authenticated student.
-- student_id is stored as 9-digit TEXT preserving leading zeros.

CREATE TABLE IF NOT EXISTS transcript_uploads (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    student_id    TEXT NOT NULL CHECK (student_id ~ '^[0-9]{9}$'),
    status        TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'succeeded', 'failed')),
    error_code    TEXT NULL,
    error_message TEXT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_transcript_uploads_student_id
    ON transcript_uploads(student_id);
