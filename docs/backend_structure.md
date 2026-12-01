# Backend Package Structure & Error Handling

This document describes the modular package layout of the Smart Campus FastAPI
backend (`backend/app/`), the unified error response contract, and how to
register new routers and domain exceptions.

## Package Layout

```text
backend/app/
├── __init__.py
├── main.py                 # create_app() factory, lifespan, and module-level `app`
├── api/
│   ├── __init__.py
│   ├── deps/
│   │   ├── __init__.py
│   │   └── identity.py     # get_current_student_id() dependency (AUTH_MODE stand-in)
│   └── v1/
│       ├── __init__.py
│       ├── router.py       # Exposes `api_router` mounted at `/api/v1`
│       ├── health.py       # GET /api/v1/health (DB only), /health/live, /health/ready
│       ├── advising.py     # GET /api/v1/advising/... eligibility and degree audit
│       ├── chat.py         # POST /api/v1/chat: streaming RAG chat over SSE
│       ├── dashboard.py    # GET /api/v1/students/me/dashboard (Task 7.3)
│       ├── eligible_courses.py # GET /api/v1/students/me/eligible-courses (Task 7.3)
│       └── transcripts.py  # POST /api/v1/transcripts/upload & GET .../uploads/{id}
├── core/
│   ├── __init__.py
│   ├── config.py           # Fail-fast Pydantic Settings singleton (`settings`)
│   └── errors.py           # `AppError` hierarchy and global exception handlers
├── db/
│   ├── __init__.py
│   ├── migrate.py          # CLI migration runner (`python -m app.db.migrate`)
│   ├── session.py          # Shared asyncpg pool (lifespan) and `get_db` dependency
│   └── chat_repository.py  # AsyncpgChatRepository and InMemoryChatRepository
├── ingestion/              # RAG chunking, embedding, and pgvector store pipeline
├── llm/                    # Provider-agnostic LLMClient protocol, fake, and httpx client
│   ├── __init__.py
│   ├── base.py             # LLMClient protocol, ChatMessage model, wire helpers
│   ├── errors.py           # Typed LLMError subclasses (429, 502, 504, 500)
│   ├── factory.py          # build_llm_client() and get_llm_client() dependency
│   ├── fake.py             # Deterministic offline FakeLLMClient for tests/dev
│   ├── openai_compatible.py# OpenAI-compatible /chat/completions httpx client
│   └── retry.py            # RetryPolicy (exponential backoff + Retry-After)
├── prompts/                # System prompt templates
│   ├── __init__.py
│   └── chat_placeholder.py # Placeholder RAG prompt (replaced by Tasks 3.2 & 3.3)
├── schemas/
│   ├── __init__.py
│   ├── chat.py             # ChatRequest, Citation, and SSE event payload schemas
│   └── errors.py           # Pydantic models for unified error responses
├── seeds/                  # Demo data seeders
├── services/               # Domain and application services
│   ├── __init__.py
│   ├── chat/               # Pluggable chat orchestration package (Task 7.2)
│   │   ├── __init__.py
│   │   ├── defaults.py     # PassthroughRouter, DefaultContextRetriever (+ Reranker), Depends factories
│   │   ├── events.py       # TokenEvent, CitationsEvent, DoneEvent, ErrorEvent
│   │   ├── orchestrator.py # DefaultChatOrchestrator with shielded finally persistence
│   │   ├── protocols.py    # IntentRouter, ContextRetriever, PromptBuilder, ChatRepository, ContextRetrievalOutcome
│   │   └── sse.py          # Single-line SSE encoder, frame parser, and `: ping` heartbeat
│   ├── course_codes.py
│   ├── course_registry.py
│   ├── degree_audit.py
│   ├── document_parser.py
│   ├── embedding_client.py # Async QueryEmbedder (LocalQueryEmbedder & FakeQueryEmbedder)
│   ├── prereq_eligibility.py
│   ├── prereq_parser.py
│   ├── reranker.py         # Pluggable Reranker protocol, BGEReranker, NoOpReranker, threshold filtering (Task 3.8)
│   └── retrieval.py        # RetrievalService over campus_knowledge (pgvector)
└── tests/                  # Unit and integration test suites
    ├── api/
    ├── ingestion/
    ├── llm/
    └── services/
```

## Registered v1 Routers (`app/api/v1/router.py`)

* `health.router` (`GET /api/v1/health`, `GET /api/v1/health/live`, `GET /api/v1/health/ready`; see `docs/embedder_warmup.md`)
* `advising.router` (`GET /api/v1/advising/students/{student_id}/eligibility`, `GET /api/v1/advising/students/{student_id}/degree-audit`)
* `chat.router` (`POST /api/v1/chat`)
* `dashboard.router` (`GET /api/v1/students/me/dashboard`)
* `eligible_courses.router` (`GET /api/v1/students/me/eligible-courses`)
* `transcripts.router` (`POST /api/v1/transcripts/upload`, `GET /api/v1/transcripts/uploads/{upload_id}`)

## Unified Error Format

Every error returned by the API uses the `ErrorResponse` envelope defined in
`app/schemas/errors.py` and registered in `app/core/errors.py`:

```json
{
  "error": {
    "code": "not_found",
    "message": "Not Found"
  }
}
```

For `422 Unprocessable Entity` (`RequestValidationError`), a sanitized
`details` list (`loc`, `msg`, `type`) is included under `error` without echoing
raw user input values:

```json
{
  "error": {
    "code": "validation_error",
    "message": "Request validation failed.",
    "details": [
      {
        "loc": ["body", "age"],
        "msg": "Input should be a valid integer, unable to parse string as an integer",
        "type": "int_parsing"
      }
    ]
  }
}
```

Unhandled exceptions return `500` with `{"error": {"code": "internal_error", "message": "An unexpected error occurred."}}`
and log the full traceback server-side via `logging.getLogger(__name__).exception(...)`.

## Adding a New v1 Router

1. Create a router module under `backend/app/api/v1/` (for example,
   `backend/app/api/v1/advising.py`):

   ```python
   from fastapi import APIRouter

   router = APIRouter(prefix="/advising", tags=["advising"])
   ```

2. Include it in `backend/app/api/v1/router.py`:

   ```python
   from app.api.v1.advising import router as advising_router

   api_router.include_router(advising_router)
   ```

## Adding a New `AppError` Subclass

Subclass `AppError` from `app.core.errors` with a specific HTTP `status_code`,
machine-readable `code`, and default safe `message`:

```python
from app.core.errors import AppError


class AdvisingContextNotFoundError(AppError):
    status_code = 404
    code = "advising_context_not_found"
    message = "No advising records matched the requested department."
```

Raising `AdvisingContextNotFoundError()` inside any route or service is
automatically caught by `app_error_handler` and serialized into the standard
`{"error": {"code": ..., "message": ...}}` JSON response.
