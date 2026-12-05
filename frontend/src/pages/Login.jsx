import { Link } from "react-router-dom";

export default function Login() {
  return (
    <div className="auth-placeholder">
      <h1>Student Login</h1>

      <p>
        Authentication will be connected to the main project's
        backend. This page is a placeholder.
      </p>

      <Link to="/register" className="text-link">
        Create an account
      </Link>
    </div>
  );
}