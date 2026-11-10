"""Pluggable protocols and data structures for chat orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import (
    Any,
    AsyncIterator,
    Dict,
    List,
    Literal,
    Optional,
    Protocol,
    Sequence,
    Union,
    runtime_checkable,
)
from uuid import UUID

from app.llm.base import ChatMessage
from app.schemas.chat import ChatDomain, Citation
from app.services.chat.events import ChatEvent
from app.services.retrieval import RetrievedChunk

SessionDomain = Literal["advising", "internships", "general"]
MessageRole = Literal["user", "assistant", "system"]


@dataclass(frozen=True)
class SessionRecord:
    """Persisted chat session metadata matching ``chat_sessions``."""

    id: UUID
    user_id: UUID
    domain: SessionDomain
    created_at: datetime
    last_message_at: datetime


@dataclass(frozen=True)
class MessageRecord:
    """Persisted chat message matching ``chat_messages``."""

    id: UUID
    session_id: UUID
    role: MessageRole
    content: str
    citations: List[Dict[str, Any]]
    prompt_version: Optional[str]
    token_count: Optional[int]
    latency_ms: Optional[int]
    created_at: datetime


@dataclass(frozen=True)
class RoutingDecision:
    """Output of :class:`IntentRouter` (replaced by Task 3.4)."""

    domain: Optional[ChatDomain]
    intent: str
    confidence: float


@dataclass(frozen=True)
class RetrievalFilters:
    """Optional metadata filters forwarded to :class:`ContextRetriever`."""

    department: Optional[str] = None
    academic_year: Optional[str] = None


@dataclass(frozen=True)
class PromptBundle:
    """Assembled system instructions, messages, and version tag (Tasks 3.2/3.3)."""

    system: str
    messages: List[ChatMessage]
    prompt_version: str


@dataclass(frozen=True)
class ChatTurnInput:
    """Normalized inputs for a single chat turn passed to :class:`ChatOrchestrator`."""

    session_id: UUID
    user_message_id: UUID
    message: str
    hint_domain: Optional[ChatDomain] = None
    department: Optional[str] = None
    academic_year: Optional[str] = None
    history: Sequence[ChatMessage] = ()


@runtime_checkable
class IntentRouter(Protocol):
    """Classifies user intent and target RAG domain (Task 3.4 plugs in here)."""

    async def route(
        self,
        message: str,
        hint_domain: Optional[ChatDomain],
        history: Sequence[ChatMessage],
    ) -> RoutingDecision:
        """Return the routing decision for ``message``."""
        ...


@runtime_checkable
class ContextRetriever(Protocol):
    """Retrieves relevant knowledge chunks for a chat turn (Tasks 3.5/3.7/3.8)."""

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> List[RetrievedChunk]:
        """Return ordered knowledge chunks matching ``query`` and ``decision``."""
        ...


@runtime_checkable
class PromptBuilder(Protocol):
    """Builds the system prompt and message list for the LLM (Tasks 3.2/3.3)."""

    def build(
        self,
        decision: RoutingDecision,
        history: Sequence[ChatMessage],
        chunks: Sequence[RetrievedChunk],
        message: str,
    ) -> PromptBundle:
        """Assemble the prompt bundle for the generation model."""
        ...


@runtime_checkable
class ChatRepository(Protocol):
    """Persistence interface over ``chat_sessions`` and ``chat_messages``."""

    async def create_session(
        self,
        domain: Optional[ChatDomain] = None,
        user_id: Optional[UUID] = None,
    ) -> SessionRecord:
        """Create and return a new chat session."""
        ...

    async def get_session(self, session_id: UUID) -> Optional[SessionRecord]:
        """Return the session with ``session_id``, or ``None`` if not found."""
        ...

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
        """Persist a single chat turn message and return its record."""
        ...

    async def load_history(
        self,
        session_id: UUID,
        *,
        max_turns: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> List[ChatMessage]:
        """Load recent ``user``/``assistant`` messages within turn and char budgets."""
        ...

    async def touch_session(self, session_id: UUID) -> None:
        """Update ``chat_sessions.last_message_at`` for ``session_id``."""
        ...


@runtime_checkable
class ChatOrchestrator(Protocol):
    """Coordinates routing, retrieval, prompt construction, streaming, and persistence."""

    def run(self, turn: ChatTurnInput) -> AsyncIterator[ChatEvent]:
        """Execute a chat turn and yield typed :data:`ChatEvent` items."""
        ...
