# Streaming Chat Endpoint (`POST /api/v1/chat`)

`POST /api/v1/chat` is the bilingual (Arabic/English) RAG streaming endpoint for
the Smart Campus assistant. It persists the user's message, routes intent,
retrieves relevant knowledge chunks from `campus_knowledge`, streams tokens over
Server-Sent Events (`text/event-stream`), and guarantees assistant message
persistence—even when a client disconnects mid-stream.

---

## Request Contract

* **Method & Path:** `POST /api/v1/chat`
* **Content-Type:** `application/json`

### Request Body (`ChatRequest`)

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `session_id` | `UUID \| null` | No | Existing session ID. When omitted or `null`, a new session is created automatically. |
| `message` | `string` | Yes | User question (whitespace-stripped; `1..CHAT_MAX_MESSAGE_CHARS`, default `4000`). |
| `domain` | `"advising" \| "internships" \| null` | No | Optional domain hint. When omitted on a new session, searches across both domains (`general`). |
| `department` | `string \| null` | No | Optional department metadata filter (e.g., `"CS"`). |
| `academic_year` | `string \| null` | No | Optional academic year metadata filter (e.g., `"2024-2025"`). |

### Example Request

```json
{
  "session_id": null,
  "message": "How many credit hours are required to graduate from CS?",
  "domain": "advising",
  "department": "CS",
  "academic_year": "2024-2025"
}
```

---

## Response Headers & SSE Framing

### HTTP Response Headers (`200 OK`)

| Header | Value | Purpose |
| :--- | :--- | :--- |
| `Content-Type` | `text/event-stream; charset=utf-8` | Server-Sent Events stream. |
| `Cache-Control` | `no-cache` | Prevents intermediate caching of token streams. |
| `X-Accel-Buffering` | `no` | Disables Nginx / reverse-proxy response buffering. |
| `Connection` | `keep-alive` | Keeps the HTTP connection open for streaming. |
| `X-Session-Id` | `<UUID>` | Session identifier available immediately in headers (even if the stream is interrupted before `done`). |

### SSE Wire Format

Every frame uses the standard two-line `event` + single-line JSON `data` format
terminated by a blank line (`\n\n`) with `ensure_ascii=False` so Arabic script
and embedded newlines (`\n` escaped as `\\n`) never split a frame:

```text
event: <name>
data: <single-line JSON>

```

If no event is emitted for `SSE_HEARTBEAT_SECONDS` (default `15` seconds), the
server sends an SSE comment frame to prevent tunnels/proxies from closing the
idle connection:

```text
: ping

```

### Event Sequence & Examples

For a successful turn, events arrive in strict order:
1. Zero or more `token` events
2. Exactly one `citations` event
3. Exactly one `done` event

```text
event: token
data: {"text":"Students must "}

event: token
data: {"text":"complete 132 credit hours [1]."}

event: citations
data: {"citations":[{"index":1,"chunk_id":"CS Old Bylaws.md#0001","source_file":"CS Old Bylaws.md","section":"Article 4","page_numbers":null,"snippet":"Students must complete 132 credit hours to graduate from CS.","score":0.91,"language":"en"}]}

event: done
data: {"session_id":"d4f8a1e2-6b19-4c91-9e1a-7c9f00112233","user_message_id":"a1b2c3d4-1111-4222-8333-444455556666","message_id":"f9e8d7c6-7777-4888-9999-000011112222","latency_ms":42}

```

---

## Error Handling

### 1. Pre-Stream HTTP Errors (Standard JSON Envelope)

Errors detected before the SSE stream starts return normal HTTP status codes
with the unified error envelope and **persist nothing**:

* **`422 Unprocessable Entity` (`validation_error`):** Missing, empty,
  whitespace-only, or oversized (`> CHAT_MAX_MESSAGE_CHARS`) message, or invalid
  `domain`.
* **`404 Not Found` (`session_not_found`):** Supplied `session_id` does not
  exist in `chat_sessions`.

```json
{
  "error": {
    "code": "session_not_found",
    "message": "Chat session '00000000-0000-0000-0000-000000000999' was not found."
  }
}
```

### 2. In-Stream Errors (`event: error`)

Once the SSE stream has started (after the user message is committed), upstream
LLM errors (`llm_timeout`, `llm_rate_limited`, `llm_auth_error`,
`llm_provider_error`, `llm_configuration_error`), retrieval/embedding errors
(`retrieval_error`, `service_unavailable`), or unexpected exceptions
(`internal_error`) terminate the stream with a single `error` event and **no
`done` event**:

```text
event: error
data: {"error":{"code":"llm_rate_limited","message":"The language model is rate limited. Please retry shortly."}}

```

If any tokens were generated before the failure or before a client disconnect,
the `finally` block persists the partial assistant message (shielded via
`asyncio.shield`). If zero tokens were generated, only the user message row is
kept.

---

## `curl` Example

```bash
curl -N -i -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "ما هي متطلبات التخرج في قسم علوم الحاسب؟", "domain": "advising"}'
```

---

## Plugging In Real Components (Tasks 3.2, 3.3, 3.4, 3.5, 3.8, 7.8)

All orchestration stages in `backend/app/services/chat/` are defined as Python
`Protocol` interfaces in `app/services/chat/protocols.py` and wired through
FastAPI `Depends` factories in `app/services/chat/defaults.py`:

1. **Intent Router (Task 3.4):** Implement `IntentRouter.route(message, hint_domain, history) -> RoutingDecision` and return it from `get_intent_router()`.
2. **Advising & Internships Prompts (Tasks 3.2 & 3.3):** Implement `PromptBuilder.build(decision, history, chunks, message) -> PromptBundle` (selecting the domain prompt by `decision.domain` and setting `prompt_version`) and return it from `get_prompt_builder()`.
3. **Re-ranking & Relevance Threshold (Task 3.8):** Off by default (`RERANKER_ENABLED=false`): `DefaultContextRetriever` then uses the dense path (`CHAT_CONTEXT_CHUNKS` chunks, optional `RETRIEVAL_DENSE_MIN_SCORE` floor). When enabled, it retrieves `RETRIEVAL_TOP_K=20` candidates via `RetrievalService`, re-ranks them via `BGEReranker` (`BAAI/bge-reranker-v2-m3`, loaded only by the startup warm-up; earlier requests get 503 `reranker_not_ready`), selects the top `RERANKER_TOP_K=5` chunks, and applies `RERANKER_THRESHOLD=-1.5`. When all candidates fall below the threshold, an explicit `status="not_found"` `ContextRetrievalOutcome` is recorded and the orchestrator returns the bilingual not-found response with `citations=[]` without calling the generation LLM. See [reranker_evaluation.md](reranker_evaluation.md) for full details.
4. **Query Rewriting & Multi-Turn Memory (Task 3.5):** Plug query rewriting into `ContextRetriever.retrieve(...)` or `IntentRouter.route(...)`, using `ChatRepository.load_history(...)`.
5. **Citation Verification & Formatting (Tasks 3.10 & 7.8):** Extend citation post-processing before `CitationsEvent` is emitted and stored in `chat_messages.citations`.

---

## Known Limitations

* **Unauthenticated (`TODO(Task 7.9)`):** The endpoint currently trusts a
  caller-supplied `session_id` and assigns new sessions to a placeholder
  anonymous user (`anonymous@smartcampus.local`). Task 7.9 will enforce JWT
  authentication and verify session ownership.
* **First-query embedder cold start (Task 1.7):** When `EMBEDDING_BACKEND=local`
  is used without startup warm-up, the first retrieval request lazily loads
  `BAAI/bge-m3` on CPU.
* **Unverified citations (Task 3.10):** The `citations` event currently lists all
  chunks provided in the prompt context rather than verifying which `[n]`
  markers the model cited in its generated text.
* **No `status` / `finish_reason` column on `chat_messages`:** Migration
  `0006_chat_persistence.sql` does not include a completion status column, so
  partial messages saved on disconnect or mid-stream error are stored in
  `chat_messages.content` as-is.
