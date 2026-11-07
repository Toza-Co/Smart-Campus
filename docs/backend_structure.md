# Backend Package Structure & Error Handling

This document describes the modular package layout of the Smart Campus FastAPI
backend (`backend/app/`), the unified error response contract, and how to
register new routers and domain exceptions.

## Package Layout

```text
backend/app/
├── __init__.py
├── main.py                 # create_app() factory and module-level `app` for uvicorn
├── api/
│   ├── __init__.py
│   └── v1/
│       ├── __init__.py
│       ├── router.py       # Exposes `api_router` mounted at `/api/v1`
│       └── health.py       # GET /api/v1/health: runs SELECT 1, 503 if DB is down
├── core/
│   ├── __init__.py
│   ├── config.py           # Fail-fast Pydantic Settings singleton (`settings`)
│   └── errors.py           # `AppError` hierarchy and global exception handlers
├── db/
│   ├── __init__.py
│   └── session.py          # Shared asyncpg pool (lifespan) and `get_db` dependency
├── ingestion/              # RAG chunking, embedding, and pgvector store pipeline
├── llm/                    # Provider-agnostic LLMClient protocol, fake, and httpx client
│   ├── __init__.py
│   ├── base.py             # LLMClient protocol, ChatMessage model, wire helpers
│   ├── errors.py           # Typed LLMError subclasses (429, 502, 504, 500)
│   ├── factory.py          # build_llm_client() and get_llm_client() dependency
│   ├── fake.py             # Deterministic offline FakeLLMClient for tests/dev
│   ├── openai_compatible.py# OpenAI-compatible /chat/completions httpx client
│   └── retry.py            # RetryPolicy (exponential backoff + Retry-After)
├── schemas/
│   ├── __init__.py
│   └── errors.py           # Pydantic models for unified error responses
├── services/               # Domain services (e.g., document_parser.py)
└── tests/                  # Unit and integration test suites
    ├── api/
    ├── ingestion/
    └── llm/
```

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
