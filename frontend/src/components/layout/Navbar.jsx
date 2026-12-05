
import { useState } from "react";
import {
  NavLink,
  Link,
  useLocation,
} from "react-router-dom";

import {
  GraduationCap,
  Menu,
  X,
  Home,
  BookOpen,
  Bot,
  CalendarDays,
  BriefcaseBusiness,
  FileText,
  ClipboardList,
  ScrollText,
  UserRound,
  ChevronDown,
} from "lucide-react";

const academicLinks = [
  {
    label: "Dashboard",
    path: "/academic-companion",
    icon: Home,
    end: true,
  },
  {
    label: "AI Assistant",
    path: "/academic-companion/assistant",
    icon: Bot,
  },
  {
    label: "Courses",
    path: "/academic-companion/courses",
    icon: BookOpen,
  },
  {
    label: "Internships",
    path: "/academic-companion/internships",
    icon: BriefcaseBusiness,
  },
  {
    label: "Deadlines",
    path: "/academic-companion/deadlines",
    icon: CalendarDays,
  },
  {
    label: "Regulations",
    path: "/academic-companion/regulations",
    icon: ScrollText,
  },
  {
    label: "Documents",
    path: "/academic-companion/documents",
    icon: FileText,
  },
];

export default function Navbar() {
  const [mobileOpen, setMobileOpen] = useState(false);
  const location = useLocation();

  const isAcademic = location.pathname.startsWith(
    "/academic-companion"
  );

  const closeMenu = () => setMobileOpen(false);

  return (
    <header className="top-navbar">
      <div className="top-navbar__inner">
        {/* Logo */}
        <Link
          to="/"
          className="top-navbar__brand"
          onClick={closeMenu}
        >
          <span className="top-navbar__logo">
            <GraduationCap size={25} />
          </span>

          <span className="top-navbar__brand-text">
            <strong>Smart Campus</strong>
            <small>Nile University</small>
          </span>
        </Link>

        {/* Desktop navigation */}
        <nav className="top-navbar__links" aria-label="Main navigation">
          <NavLink to="/" end>
            Home
          </NavLink>

          <div className="top-navbar__dropdown">
            <NavLink
              to="/academic-companion"
              className={
                isAcademic ? "top-navbar__active" : ""
              }
            >
              Academic Companion
              <ChevronDown size={15} />
            </NavLink>

            <div className="top-navbar__dropdown-menu">
              {academicLinks.map(({ label, path, icon: Icon, end }) => (
                <NavLink
                  key={path}
                  to={path}
                  end={end}
                  onClick={closeMenu}
                >
                  <Icon size={17} />
                  {label}
                </NavLink>
              ))}
            </div>
          </div>

          <NavLink to="/profile">
            Profile
          </NavLink>
        </nav>

        {/* Account button */}
        <div className="top-navbar__actions">
          <Link to="/login" className="top-navbar__login">
            <UserRound size={17} />
            Login
          </Link>

          <button
            type="button"
            className="top-navbar__mobile-toggle"
            aria-label={mobileOpen ? "Close menu" : "Open menu"}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen(!mobileOpen)}
          >
            {mobileOpen ? <X size={24} /> : <Menu size={24} />}
          </button>
        </div>
      </div>

      {/* Academic page navigation bar */}
      {isAcademic && (
        <nav
          className="academic-top-menu"
          aria-label="Academic Companion navigation"
        >
          <div className="academic-top-menu__inner">
            {academicLinks.map(({ label, path, icon: Icon, end }) => (
              <NavLink
                key={path}
                to={path}
                end={end}
                onClick={closeMenu}
                className={({ isActive }) =>
                  `academic-top-menu__link ${
                    isActive ? "is-active" : ""
                  }`
                }
              >
                <Icon size={17} />
                <span>{label}</span>
              </NavLink>
            ))}
          </div>
        </nav>
      )}

      {/* Mobile dropdown */}
      {mobileOpen && (
        <nav
          className="top-navbar__mobile-menu"
          aria-label="Mobile navigation"
        >
          <NavLink to="/" onClick={closeMenu}>
            Home
          </NavLink>

          <NavLink
            to="/academic-companion"
            onClick={closeMenu}
          >
            Academic Companion
          </NavLink>

          {academicLinks.map(({ label, path, icon: Icon, end }) => (
            <NavLink
              key={path}
              to={path}
              end={end}
              onClick={closeMenu}
            >
              <Icon size={17} />
              {label}
            </NavLink>
          ))}

          <NavLink to="/profile" onClick={closeMenu}>
            Profile
          </NavLink>

          <NavLink to="/login" onClick={closeMenu}>
            Login
          </NavLink>
        </nav>
      )}
    </header>
  );
}
