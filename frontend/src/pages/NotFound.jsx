import { Link } from "react-router-dom";

export default function NotFound() {
  return (
    <div className="not-found">
      <h1>404</h1>
      <h2>Page not found</h2>

      <p>The page you requested does not exist.</p>

      <Link className="btn btn-primary" to="/">
        Back to Home
      </Link>
    </div>
  );
}