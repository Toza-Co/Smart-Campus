import { Link } from "react-router-dom";
import { Bell, CircleUserRound } from "lucide-react";

export default function Navbar() {
  return (
    <header className="navbar">
      <Link to="/" className="brand">
        <span className="brand-logo">NU</span>

        <div>
          <strong>University Companion</strong>
          <small>Student Portal</small>
        </div>
      </Link>

      <div className="navbar-actions">
        <span className="demo-tag">Prototype</span>

        <Link to="/academic-companion/deadlines" aria-label="Deadlines">
          <Bell size={21} />
        </Link>

        <Link to="/profile" aria-label="Profile">
          <CircleUserRound size={28} />
        </Link>
      </div>
    </header>
  );
}