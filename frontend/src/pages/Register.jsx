import { Link } from "react-router-dom";

export default function Register() {
  return (
    <div className="auth-placeholder">
      <h1>Student Registration</h1>

      <p>
        Account registration will be implemented when the
        shared authentication backend is ready.
      </p>

      <Link to="/login" className="text-link">
        Already have an account?
      </Link>
    </div>
  );
}