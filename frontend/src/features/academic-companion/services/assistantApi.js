import {
  API_BASE_URL,
  ApiError,
  authHeaders,
  toApiError,
} from "../../../services/api";

const CHAT_ENDPOINT = `${API_BASE_URL}/api/v1/chat`;

/**
 * Send a chat turn to the backend assistant endpoint (POST /api/v1/chat).
 *
 * The endpoint may respond either with a Server-Sent Events stream
 * (Content-Type: text/event-stream) or with a single JSON object — this
 * client handles both transparently, so the backend can start plain and
 * switch to streaming later without any frontend change.
 *
 * Request body:
 *   { "message": string, "history": Array<{ role, content }> }
 *
 * Expected SSE frames (backend contract):
 *   data: {"delta": "partial text"}      // one per token/chunk
 *   data: {"sources": [{ title, url }]}  // optional, usually near the end
 *   data: [DONE]                          // terminates the stream
 * OpenAI-style frames ({"choices":[{"delta":{"content": "..."}}]}) — e.g. a
 * vLLM/TGI Colab endpoint proxied verbatim — are also understood.
 *
 * Expected non-streaming JSON:
 *   { "content": string, "sources"?: Array<{ title, url }> }
 *
 * @param {string} message                              latest user message
 * @param {object} [opts]
 * @param {Array<{role:string, content:string}>} [opts.history] prior turns
 * @param {(delta: string, fullText: string) => void} [opts.onToken]
 *        invoked for each streamed chunk (SSE responses only)
 * @param {AbortSignal} [opts.signal]                   optional abort signal
 * @returns {Promise<{ role: string, content: string, sources: Array }>}
 */
export async function getAssistantResponse(message, opts = {}) {
  const {
    sessionId = null,
    domain = null,
    department = null,
    academicYear = null,
    onToken,
    signal,
  } = opts;

  const payload = { message };
  if (sessionId) payload.session_id = sessionId;
  if (domain) payload.domain = domain;
  if (department) payload.department = department;
  if (academicYear) payload.academic_year = academicYear;

  let response;
  try {
    response = await fetch(CHAT_ENDPOINT, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream, application/json",
        // Identify the signed-in student so answers can use their record.
        ...authHeaders(),
      },
      body: JSON.stringify(payload),
      signal,
    });
  } catch (cause) {
    if (cause?.name === "AbortError") throw cause;
    throw new ApiError("Cannot reach the server. Is the backend running?", {
      code: "network_error",
    });
  }

  if (!response.ok) {
    throw await toApiError(response);
  }

  const contentType = response.headers.get("content-type") || "";
  const headerSessionId = response.headers.get("x-session-id") || sessionId;

  if (contentType.includes("text/event-stream") && response.body) {
    return readSseStream(response, onToken, headerSessionId);
  }

  // Plain JSON response (non-streaming backend).
  return normalizeResult(await response.json(), headerSessionId);
}

function formatCitationsAsSources(citations = []) {
  return citations.map((c, idx) => {
    const num = c.index ?? idx + 1;
    const sectionPart = c.section ? ` · ${c.section}` : "";
    const pagesPart =
      Array.isArray(c.page_numbers) && c.page_numbers.length > 0
        ? ` (p. ${c.page_numbers.join(", ")})`
        : "";
    return {
      title: `[${num}] ${c.source_file}${sectionPart}${pagesPart}`,
      url: `#citation-${c.chunk_id || num}`,
    };
  });
}

function normalizeResult(data = {}, sessionId = null) {
  const rawSources = Array.isArray(data.sources)
    ? data.sources
    : Array.isArray(data.citations)
      ? formatCitationsAsSources(data.citations)
      : [];
  return {
    role: "assistant",
    content: data.content ?? data.reply ?? data.message ?? "",
    sources: rawSources,
    sessionId: data.session_id ?? sessionId,
  };
}

async function readSseStream(response, onToken, initialSessionId = null) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();

  let buffer = "";
  let content = "";
  let sources = [];
  let resolvedSessionId = initialSessionId;

  const pushDelta = (delta) => {
    if (!delta) return;
    content += delta;
    onToken?.(delta, content);
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });

    // SSE events are separated by a blank line; keep the trailing partial.
    const events = buffer.split("\n\n");
    buffer = events.pop() ?? "";

    for (const event of events) {
      for (const line of event.split("\n")) {
        const trimmed = line.trim();
        if (!trimmed.startsWith("data:")) continue;

        const payload = trimmed.slice(5).trim();
        if (!payload || payload === "[DONE]") continue;

        let parsed;
        try {
          parsed = JSON.parse(payload);
        } catch {
          // A raw, unwrapped text token.
          pushDelta(payload);
          continue;
        }

        if (typeof parsed.text === "string") {
          pushDelta(parsed.text);
        } else if (typeof parsed.delta === "string") {
          pushDelta(parsed.delta);
        } else if (typeof parsed.token === "string") {
          pushDelta(parsed.token);
        } else if (typeof parsed.choices?.[0]?.delta?.content === "string") {
          pushDelta(parsed.choices[0].delta.content);
        }

        // Terminal `error` event, e.g. the LLM is temporarily unavailable.
        // Show the backend's short message instead of an empty reply.
        if (typeof parsed.error?.message === "string" && parsed.error.message) {
          pushDelta(content ? `\n\n${parsed.error.message}` : parsed.error.message);
        }

        if (Array.isArray(parsed.citations)) {
          sources = formatCitationsAsSources(parsed.citations);
        } else if (Array.isArray(parsed.sources)) {
          sources = parsed.sources;
        }

        if (typeof parsed.session_id === "string") {
          resolvedSessionId = parsed.session_id;
        }
      }
    }
  }

  return {
    role: "assistant",
    content,
    sources,
    sessionId: resolvedSessionId,
  };
}
