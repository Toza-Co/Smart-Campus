import { Link } from "react-router-dom";
import { Bell, CircleUserRound } from "lucide-react";

export default function Navbar() {
  return (
    <header className="navbar">
      <Link to="/" className="brand">
        <img
          className="brand-logo"
          src="/images/NU-Horizontal.png"
          alt="Nile University"
        />
      </Link>

      <div className="navbar-actions">
        <span className="demo-tag">Prototype</span>

        <Link
          className="navbar-action-link"
          to="/academic-companion/deadlines"
          aria-label="Deadlines"
        >
          <Bell size={21} />
        </Link>

        <Link className="navbar-action-link" to="/profile" aria-label="Profile">
          <CircleUserRound size={28} />
        </Link>
      </div>
    </header>
  );
}