const CONFIGURED_API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000"
).replace(/\/+$/, "");

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/**
 * "localhost" in the API address means the device running the browser. When
 * the dev site is opened from a phone on the network, that would be the phone
 * itself, so in development the requests go to the Vite dev server instead,
 * which forwards /api to the backend (see `server.proxy` in vite.config.js).
 */
function resolveApiBaseUrl() {
  if (!import.meta.env.DEV || typeof window === "undefined") {
    return CONFIGURED_API_BASE_URL;
  }

  try {
    const apiHost = new URL(CONFIGURED_API_BASE_URL).hostname;
    const pageHost = window.location.hostname;
    if (LOCAL_HOSTS.has(apiHost) && !LOCAL_HOSTS.has(pageHost)) return "";
  } catch {
    /* not an absolute URL: use it as given */
  }

  return CONFIGURED_API_BASE_URL;
}

export const API_BASE_URL = resolveApiBaseUrl();

export const API_V1 = `${API_BASE_URL}/api/v1`;

const STUDENT_ID_KEY = "smartcampus.studentId";

/**
 * Temporary identity stand-in. The backend (AUTH_MODE=dev) reads the student
 * from the `X-Student-Id` header. Replace with a JWT once the university
 * backend login is connected (backend Task 7.9).
 */
export function getStoredStudentId() {
  try {
    return localStorage.getItem(STUDENT_ID_KEY);
  } catch {
    return null;
  }
}

export function setStoredStudentId(studentId) {
  try {
    if (studentId) localStorage.setItem(STUDENT_ID_KEY, studentId);
    else localStorage.removeItem(STUDENT_ID_KEY);
  } catch {
    /* storage unavailable: identity then lives only in React state */
  }
}

/** Error carrying the backend's unified envelope: { error: { code, message } }. */
export class ApiError extends Error {
  constructor(message, { status = 0, code = "unknown" } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** Headers every request to the backend should carry (identity). */
export function authHeaders() {
  const studentId = getStoredStudentId();
  return studentId ? { "X-Student-Id": studentId } : {};
}

/** Turn a failed fetch Response into an ApiError using the backend envelope. */
export async function toApiError(response) {
  let code = "http_error";
  let message = `Request failed (${response.status})`;
  try {
    const body = await response.json();
    if (body?.error) {
      code = body.error.code || code;
      message = body.error.message || message;
    }
  } catch {
    /* non-JSON body */
  }
  return new ApiError(message, { status: response.status, code });
}

/**
 * JSON request to `${API_BASE_URL}/api/v1${path}` (path starts with "/").
 * Throws ApiError on network failure or non-2xx.
 */
export async function apiRequest(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_V1}${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders(),
        ...options.headers,
      },
    });
  } catch (cause) {
    if (cause?.name === "AbortError") throw cause;
    throw new ApiError("Cannot reach the server. Is the backend running?", {
      code: "network_error",
    });
  }

  if (!response.ok) throw await toApiError(response);
  return response.json();
}
