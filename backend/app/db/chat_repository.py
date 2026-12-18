"""PostgreSQL (asyncpg) and in-memory implementations of ``ChatRepository``.

The asyncpg implementation acquires a dedicated connection from the shared pool
for every repository operation (``async with self._pool.acquire() as conn``) so
streaming generators never hold or reuse a request-scoped connection across the
lifetime of an SSE stream.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union, cast
from uuid import UUID, uuid4

import asyncpg

from app.core.config import settings
from app.db.session import DB_UNAVAILABLE_ERRORS, DatabaseUnavailableError
from app.llm.base import ChatMessage
from app.schemas.chat import ChatDomain, Citation
from app.services.chat.protocols import (
    MessageRecord,
    MessageRole,
    SessionDomain,
    SessionRecord,
)

# TODO(Task 7.9): Replace the unauthenticated anonymous user fallback once JWT
# authentication and user resolution are wired into chat endpoints.
ANONYMOUS_USER_ID = UUID("00000000-0000-0000-0000-000000000001")
ANONYMOUS_USER_EMAIL = "anonymous@smartcampus.local"

_ENSURE_ANONYMOUS_USER_SQL = """
INSERT INTO users (id, email, role)
VALUES ($1, $2, 'student')
ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
RETURNING id
"""

_CREATE_SESSION_SQL = """
INSERT INTO chat_sessions (user_id, domain)
VALUES ($1, $2)
RETURNING id, user_id, domain, created_at, last_message_at
"""

_GET_SESSION_SQL = """
SELECT id, user_id, domain, created_at, last_message_at
FROM chat_sessions
WHERE id = $1
"""

_TOUCH_SESSION_SQL = """
UPDATE chat_sessions
SET last_message_at = now()
WHERE id = $1
"""

_ADD_MESSAGE_SQL = """
INSERT INTO chat_messages (
    session_id,
    role,
    content,
    citations,
    prompt_version,
    token_count,
    latency_ms
)
VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)
RETURNING
    id,
    session_id,
    role,
    content,
    citations,
    prompt_version,
    token_count,
    latency_ms,
    created_at
"""

_LOAD_HISTORY_SQL = """
SELECT role, content
FROM chat_messages
WHERE session_id = $1
  AND role IN ('user', 'assistant')
ORDER BY created_at DESC
LIMIT $2
"""


_FIND_USER_FOR_STUDENT_SQL = """
SELECT id
FROM users
WHERE student_id = $1
"""

# Keyset pagination, oldest first; (created_at, id) breaks ties deterministically.
# Served by idx_chat_messages_session_created (session_id, created_at).
_LIST_MESSAGES_SQL = """
SELECT id, session_id, role, content, citations, prompt_version, token_count,
       latency_ms, created_at
FROM chat_messages
WHERE session_id = $1
  AND role IN ('user', 'assistant')
  AND ($2::timestamptz IS NULL OR (created_at, id) > ($2::timestamptz, $3::uuid))
ORDER BY created_at, id
LIMIT $4
"""

MessageCursor = Tuple[datetime, UUID]


def _decode_citations(raw: Any) -> List[Any]:
    """jsonb ``citations`` as a Python list; anything else becomes ``[]``.

    Items are not checked here; :func:`citations_from_stored` converts them.
    """
    value = raw
    if isinstance(raw, (str, bytes)):
        try:
            value = json.loads(raw)
        except ValueError:
            return []
    return list(value) if isinstance(value, list) else []


def _resolve_session_domain(domain: Optional[ChatDomain]) -> SessionDomain:
    """Map an optional request domain to a valid ``chat_sessions.domain`` value."""
    if domain in ("advising", "internships"):
        return domain
    return "general"


def _normalize_citations(
    citations: Optional[Sequence[Union[Citation, Dict[str, Any]]]],
) -> List[Dict[str, Any]]:
    """Store citations in the shared :class:`Citation` shape (Task 7.8).

    Dicts are validated through :class:`Citation`, so only the official shape
    is ever written; the dump matches the ``citations`` SSE payload exactly.
    """
    if not citations:
        return []
    normalized: List[Dict[str, Any]] = []
    for item in citations:
        citation = (
            item if isinstance(item, Citation) else Citation.model_validate(dict(item))
        )
        normalized.append(citation.model_dump(mode="json"))
    return normalized


def _apply_history_budget(
    newest_first_rows: Sequence[tuple[str, str]],
    max_turns: int,
    max_chars: int,
) -> List[ChatMessage]:
    """Keep up to ``max_turns`` newest messages within ``max_chars`` (oldest dropped first)."""
    if max_turns <= 0 or max_chars <= 0:
        return []

    kept_reversed: List[ChatMessage] = []
    used_chars = 0
    for role, content in list(newest_first_rows)[:max_turns]:
        if role not in ("user", "assistant") or not content:
            continue
        msg_len = len(content)
        if used_chars + msg_len > max_chars:
            break
        used_chars += msg_len
        kept_reversed.append(ChatMessage(role=cast(Any, role), content=content))

    kept_reversed.reverse()
    return kept_reversed


class AsyncpgChatRepository:
    """PostgreSQL implementation of :class:`ChatRepository` using ``asyncpg.Pool``."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create_session(
        self,
        domain: Optional[ChatDomain] = None,
        user_id: Optional[UUID] = None,
    ) -> SessionRecord:
        """Create a new row in ``chat_sessions`` (provisioning anonymous user if needed)."""
        session_domain = _resolve_session_domain(domain)
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    resolved_user_id = user_id
                    if resolved_user_id is None:
                        resolved_user_id = await conn.fetchval(
                            _ENSURE_ANONYMOUS_USER_SQL,
                            ANONYMOUS_USER_ID,
                            ANONYMOUS_USER_EMAIL,
                        )
                    row = await conn.fetchrow(
                        _CREATE_SESSION_SQL,
                        resolved_user_id,
                        session_domain,
                    )
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc

        assert row is not None
        return SessionRecord(
            id=row["id"],
            user_id=row["user_id"],
            domain=cast(SessionDomain, row["domain"]),
            created_at=row["created_at"],
            last_message_at=row["last_message_at"],
        )

    async def get_session(self, session_id: UUID) -> Optional[SessionRecord]:
        """Fetch a session by ``session_id``, or ``None`` if it does not exist."""
        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(_GET_SESSION_SQL, session_id)
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc

        if row is None:
            return None
        return SessionRecord(
            id=row["id"],
            user_id=row["user_id"],
            domain=cast(SessionDomain, row["domain"]),
            created_at=row["created_at"],
            last_message_at=row["last_message_at"],
        )

    async def add_message(
        self,
        session_id: UUID,
        role: MessageRole,
        content: str,
        *,
        citations: Optional[Sequence[Union[Citation, Dict[str, Any]]]] = None,
        prompt_version: Optional[str] = None,
        token_count: Optional[int] = None,
        latency_ms: Optional[int] = None,
    ) -> MessageRecord:
        """Insert a message row into ``chat_messages``."""
        citation_dicts = _normalize_citations(citations)
        citations_json = json.dumps(citation_dicts, ensure_ascii=False)
        safe_token_count = max(0, int(token_count)) if token_count is not None else None
        safe_latency_ms = max(0, int(latency_ms)) if latency_ms is not None else None

        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    _ADD_MESSAGE_SQL,
                    session_id,
                    role,
                    content,
                    citations_json,
                    prompt_version,
                    safe_token_count,
                    safe_latency_ms,
                )
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc

        assert row is not None
        raw_citations = row["citations"]
        if isinstance(raw_citations, str):
            parsed_citations: List[Dict[str, Any]] = json.loads(raw_citations)
        elif isinstance(raw_citations, list):
            parsed_citations = list(raw_citations)
        else:
            parsed_citations = citation_dicts

        return MessageRecord(
            id=row["id"],
            session_id=row["session_id"],
            role=cast(MessageRole, row["role"]),
            content=row["content"],
            citations=parsed_citations,
            prompt_version=row["prompt_version"],
            token_count=row["token_count"],
            latency_ms=row["latency_ms"],
            created_at=row["created_at"],
        )

    async def load_history(
        self,
        session_id: UUID,
        *,
        max_turns: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> List[ChatMessage]:
        """Load the most recent ``user``/``assistant`` turns within character budget."""
        turns_limit = settings.CHAT_HISTORY_TURNS if max_turns is None else max_turns
        chars_limit = (
            settings.CHAT_HISTORY_MAX_CHARS if max_chars is None else max_chars
        )
        if turns_limit <= 0 or chars_limit <= 0:
            return []

        try:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(_LOAD_HISTORY_SQL, session_id, turns_limit)
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc

        newest_first = [(str(r["role"]), str(r["content"])) for r in rows]
        return _apply_history_budget(newest_first, turns_limit, chars_limit)

    async def touch_session(self, session_id: UUID) -> None:
        """Update ``chat_sessions.last_message_at`` to ``now()``."""
        try:
            async with self._pool.acquire() as conn:
                await conn.execute(_TOUCH_SESSION_SQL, session_id)
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc

    async def find_user_for_student(self, student_id: str) -> Optional[UUID]:
        """``users.id`` linked to a 9-digit student ID (``users.student_id``)."""
        try:
            async with self._pool.acquire() as conn:
                value = await conn.fetchval(_FIND_USER_FOR_STUDENT_SQL, int(student_id))
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc
        return cast(Optional[UUID], value)

    async def list_messages(
        self,
        session_id: UUID,
        *,
        limit: int,
        after: Optional[MessageCursor] = None,
    ) -> List[MessageRecord]:
        """``user``/``assistant`` messages, oldest first, after ``after``."""
        after_at, after_id = after if after is not None else (None, None)
        try:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    _LIST_MESSAGES_SQL, session_id, after_at, after_id, limit
                )
        except DB_UNAVAILABLE_ERRORS as exc:
            raise DatabaseUnavailableError() from exc
        return [
            MessageRecord(
                id=row["id"],
                session_id=row["session_id"],
                role=cast(MessageRole, row["role"]),
                content=row["content"],
                citations=_decode_citations(row["citations"]),
                prompt_version=row["prompt_version"],
                token_count=row["token_count"],
                latency_ms=row["latency_ms"],
                created_at=row["created_at"],
            )
            for row in rows
        ]


class InMemoryChatRepository:
    """In-memory :class:`ChatRepository` for fast, dependency-free unit tests."""

    def __init__(self) -> None:
        self.sessions: Dict[UUID, SessionRecord] = {}
        self.messages: Dict[UUID, List[MessageRecord]] = {}
        # 9-digit student ID -> users.id (stands in for users.student_id)
        self.student_users: Dict[str, UUID] = {}

    async def create_session(
        self,
        domain: Optional[ChatDomain] = None,
        user_id: Optional[UUID] = None,
    ) -> SessionRecord:
        now = datetime.now(timezone.utc)
        session = SessionRecord(
            id=uuid4(),
            user_id=user_id if user_id is not None else ANONYMOUS_USER_ID,
            domain=_resolve_session_domain(domain),
            created_at=now,
            last_message_at=now,
        )
        self.sessions[session.id] = session
        self.messages.setdefault(session.id, [])
        return session

    async def get_session(self, session_id: UUID) -> Optional[SessionRecord]:
        return self.sessions.get(session_id)

    async def add_message(
        self,
        session_id: UUID,
        role: MessageRole,
        content: str,
        *,
        citations: Optional[Sequence[Union[Citation, Dict[str, Any]]]] = None,
        prompt_version: Optional[str] = None,
        token_count: Optional[int] = None,
        latency_ms: Optional[int] = None,
    ) -> MessageRecord:
        if session_id not in self.sessions:
            raise ValueError(f"Unknown session_id: {session_id}")
        record = MessageRecord(
            id=uuid4(),
            session_id=session_id,
            role=role,
            content=content,
            citations=_normalize_citations(citations),
            prompt_version=prompt_version,
            token_count=max(0, int(token_count)) if token_count is not None else None,
            latency_ms=max(0, int(latency_ms)) if latency_ms is not None else None,
            created_at=datetime.now(timezone.utc),
        )
        self.messages.setdefault(session_id, []).append(record)
        return record

    async def load_history(
        self,
        session_id: UUID,
        *,
        max_turns: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> List[ChatMessage]:
        turns_limit = settings.CHAT_HISTORY_TURNS if max_turns is None else max_turns
        chars_limit = (
            settings.CHAT_HISTORY_MAX_CHARS if max_chars is None else max_chars
        )
        session_msgs = self.messages.get(session_id, [])
        newest_first = [
            (m.role, m.content)
            for m in reversed(session_msgs)
            if m.role in ("user", "assistant")
        ]
        return _apply_history_budget(newest_first, turns_limit, chars_limit)

    async def touch_session(self, session_id: UUID) -> None:
        existing = self.sessions.get(session_id)
        if existing is not None:
            self.sessions[session_id] = SessionRecord(
                id=existing.id,
                user_id=existing.user_id,
                domain=existing.domain,
                created_at=existing.created_at,
                last_message_at=datetime.now(timezone.utc),
            )

    async def find_user_for_student(self, student_id: str) -> Optional[UUID]:
        return self.student_users.get(student_id)

    async def list_messages(
        self,
        session_id: UUID,
        *,
        limit: int,
        after: Optional[MessageCursor] = None,
    ) -> List[MessageRecord]:
        rows = sorted(
            (
                m
                for m in self.messages.get(session_id, [])
                if m.role in ("user", "assistant")
            ),
            key=lambda m: (m.created_at, m.id),
        )
        if after is not None:
            rows = [m for m in rows if (m.created_at, m.id) > after]
        return rows[:limit]

    def get_messages(self, session_id: UUID) -> List[MessageRecord]:
        """Return a copy of all stored messages for ``session_id`` in order."""
        return list(self.messages.get(session_id, []))
