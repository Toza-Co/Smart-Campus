# LLM Client Layer (`app.llm`)

This document describes the provider-agnostic LLM client layer introduced in
Task 7.7. It places text generation behind a runtime-checkable `LLMClient`
protocol so providers can be swapped via configuration and **CI/tests never
call a real API**.

---

## Architecture & Protocol

All LLM consumers (the `/api/v1/chat` SSE endpoint in Task 7.2, the intent
router in Task 3.4, and the query rewriter in Task 3.5) depend on the
`LLMClient` protocol in `backend/app/llm/base.py`:

```python
from fastapi import APIRouter, Depends
from app.llm import ChatMessage, LLMClient, get_llm_client

router = APIRouter()

@router.post("/example")
async def example(llm: LLMClient = Depends(get_llm_client)) -> dict[str, str]:
    messages = [ChatMessage(role="user", content="What is the CS credit limit?")]
    reply = await llm.complete(messages, system="Answer from the bylaws only.")
    return {"reply": reply}
```

For streaming SSE responses:

```python
async for token in llm.stream(messages, system="Answer from the bylaws only."):
    yield token
```

For structured JSON outputs (intent classification / routing):

```python
raw_json = await llm.complete(
    messages,
    system="Return JSON with keys `intent` and `confidence`.",
    json_mode=True,
)
```

---

## Provider Selection & `.env` Configuration

The active backend is selected at startup by `LLM_PROVIDER` (`build_llm_client`
in `backend/app/llm/factory.py`) and stored on `app.state.llm_client` inside the
FastAPI lifespan.

| `LLM_PROVIDER` | Implementation | Network? | When to use |
|---|---|---|---|
| `fake` *(default)* | `FakeLLMClient` | Never | Unit tests, CI, and day-to-day local development (preserves free-tier quotas). |
| `openai_compatible` | `OpenAICompatibleClient` | Yes (`httpx`) | Staging, production, and manual end-to-end testing with a real model. |

### Switching Between OpenAI-Compatible Providers

Because `OpenAICompatibleClient` speaks the standard
`POST {LLM_BASE_URL}/chat/completions` JSON + SSE wire protocol over `httpx`,
switching providers requires only `.env` changes:

| Provider | `LLM_BASE_URL` | Example `DEFAULT_LLM_MODEL` | `LLM_API_KEY` |
|---|---|---|---|
| **OpenAI** | `https://api.openai.com/v1` | `gpt-4o-mini` | `sk-...` |
| **Google Gemini** | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.0-flash` | `AIza...` |
| **Groq** | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | `gsk_...` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.3-70b-instruct` | `sk-or-...` |
| **Ollama (local)** | `http://localhost:11434/v1` | `qwen2.5:7b` | *(leave empty)* |

---

## Timeouts, Retries, and Backoff

Configured via `.env` / `app.core.config.Settings`:

- `LLM_TIMEOUT_SECONDS` (default `30.0`): Per-request timeout applied to
  connect, read, write, and pool operations.
- `LLM_MAX_RETRIES` (default `2`): Number of retry attempts after the initial
  attempt on transient failures.
- `LLM_RETRY_BACKOFF_SECONDS` (default `0.5`) & `LLM_RETRY_MAX_BACKOFF_SECONDS`
  (default `8.0`): Exponential backoff `base * 2**attempt + jitter`, capped at
  `max_delay`. If an HTTP `429` response includes a numeric `Retry-After`
  header, that value is honored (also capped at `LLM_RETRY_MAX_BACKOFF_SECONDS`).

### Streaming Retry Safety Rule

In `stream()`, retries are attempted **only before the first token is yielded**
to the caller. Once at least one token has been sent downstream, any mid-stream
transport error immediately raises a typed `LLMError` so the user never sees
duplicated partial text.

---

## Typed Error Hierarchy

All LLM exceptions inherit from `LLMError(AppError)` in
`backend/app/llm/errors.py` and automatically serialize into the unified
`{"error": {"code": ..., "message": ...}}` envelope without exposing tracebacks,
prompts, or API keys:

| Exception | HTTP Status | `error.code` | Retryable? | Trigger |
|---|---|---|---|---|
| `LLMRateLimitError` | `429` | `llm_rate_limited` | Yes | Upstream HTTP `429` (exposes `.retry_after`). |
| `LLMTimeoutError` | `504` | `llm_timeout` | Yes | `httpx.TimeoutException`. |
| `LLMAuthenticationError` | `502` | `llm_auth_error` | **No** | Upstream HTTP `401` or `403` (server key issue). |
| `LLMProviderError` | `502` | `llm_provider_error` | 5xx / transport only | Upstream 5xx, non-auth 4xx, connect/read error, or malformed payload. |
| `LLMConfigurationError` | `500` | `llm_configuration_error` | **No** | Unknown `LLM_PROVIDER` or uninitialised `app.state.llm_client`. |

---

## Testing with `FakeLLMClient`

Never call a real LLM API in automated tests. Construct `FakeLLMClient`
directly or override `get_llm_client`:

```python
from app.llm import ChatMessage, FakeLLMClient, LLMRateLimitError

# 1. Canned responses (cycled in order)
fake = FakeLLMClient(responses=["Article 5 states...", "Second reply"])
reply = await fake.complete([ChatMessage(role="user", content="Question")])

# 2. Inspect recorded calls: (messages, system, json_mode)
assert len(fake.calls) == 1

# 3. Simulate rate-limit or mid-stream failure
failing = FakeLLMClient(
    responses=["one two three four"],
    error=LLMRateLimitError(retry_after=1.0),
    error_after_tokens=2,
)
```
