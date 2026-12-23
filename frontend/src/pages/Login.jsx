import { useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../context/AuthContext";
import { apiRequest } from "../services/api";

const STUDENT_ID_PATTERN = /^[0-9]{9}$/;

export default function Login() {
  const { isAuthenticated, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  // Page that sent the user here (RequireAuth), else the signed-in Student Hub.
  const from = location.state?.from;
  const hasProtectedTarget =
    Boolean(from?.pathname) &&
    from.pathname.startsWith("/") &&
    !from.pathname.startsWith("//") &&
    from.pathname !== "/" &&
    from.pathname !== "/login" &&
    from.pathname !== "/register";
  const afterLogin = hasProtectedTarget
    ? `${from.pathname}${from.search || ""}${from.hash || ""}`
    : "/";
  const afterLoginState = hasProtectedTarget ? from.state : undefined;
  const [studentId, setStudentId] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  if (isAuthenticated) {
    return <Navigate to={afterLogin} replace state={afterLoginState} />;
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const id = studentId.trim();

    if (!STUDENT_ID_PATTERN.test(id)) {
      setError("Enter your 9-digit student ID.");
      return;
    }

    setSubmitting(true);
    setError("");

    // Demo login (backend AUTH_MODE=dev): checks that the student ID exists.
    try {
      await apiRequest("/auth/demo-login", {
        method: "POST",
        body: JSON.stringify({ student_id: id }),
      });
      login(id);
      navigate(afterLogin, { replace: true, state: afterLoginState });
    } catch (err) {
      setError(
        err?.code === "feature_disabled"
          ? "Demo login is turned off on the server (AUTH_MODE must be dev)."
          : err?.message || "Could not sign in. Please try again."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="auth-placeholder">
      <h1>Student Login</h1>

      <p>
        Enter your 9-digit Nile University student ID to open your
        Smart Campus workspace.
      </p>

      <form onSubmit={handleSubmit} noValidate>
        <input
          type="text"
          inputMode="numeric"
          autoComplete="off"
          maxLength={9}
          placeholder="9-digit student ID"
          aria-label="Student ID"
          value={studentId}
          onChange={(event) => setStudentId(event.target.value)}
        />

        {error && <p role="alert">{error}</p>}

        <button type="submit" className="btn btn-primary" disabled={submitting}>
          {submitting ? "Signing in…" : "Sign in"}
        </button>
      </form>

      <Link to="/" className="text-link">
        Back to Home
      </Link>
    </div>
  );
}
