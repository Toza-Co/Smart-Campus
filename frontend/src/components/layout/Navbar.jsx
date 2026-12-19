
import { useEffect, useRef, useState } from "react";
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
  ScrollText,
  UserRound,
  ChevronDown,
  LogOut,
} from "lucide-react";

import { useAuth } from "../../context/AuthContext";
import ThemeToggle from "../../theme/ThemeToggle";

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
  const location = useLocation();
  const academicMenuRef = useRef(null);

  // On narrow screens the academic menu scrolls sideways; keep the current
  // section's chip in view.
  useEffect(() => {
    const strip = academicMenuRef.current;
    const active = strip?.querySelector(".is-active");
    if (!strip || !active || strip.scrollWidth <= strip.clientWidth) return;

    const offset =
      active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
    strip.scrollLeft = Math.max(0, offset);
  }, [location.pathname]);
  const { isAuthenticated, studentId, logout } = useAuth();

  // The mobile menu stays open only on the page where it was opened, so any
  // navigation (links, back button, redirects) closes it.
  const [menuOpenedAt, setMenuOpenedAt] = useState(null);
  const mobileOpen = menuOpenedAt === location.pathname;
  const closeMenu = () => setMenuOpenedAt(null);
  const toggleMenu = () =>
    setMenuOpenedAt(mobileOpen ? null : location.pathname);

  useEffect(() => {
    if (!mobileOpen) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape") setMenuOpenedAt(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);

  const signOut = () => {
    closeMenu();
    // Signed-out visitors on protected pages are sent to /login by RequireAuth.
    logout();
  };

  const isAcademic = location.pathname.startsWith(
    "/academic-companion"
  );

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
          <ThemeToggle />

          {isAuthenticated ? (
            <button
              type="button"
              className="top-navbar__login"
              onClick={signOut}
              title={`Signed in as student ${studentId}`}
            >
              <LogOut size={17} />
              Sign out
            </button>
          ) : (
            <Link to="/login" className="top-navbar__login">
              <UserRound size={17} />
              Login
            </Link>
          )}

          <button
            type="button"
            className="top-navbar__mobile-toggle"
            aria-label={mobileOpen ? "Close menu" : "Open menu"}
            aria-expanded={mobileOpen}
            aria-controls="mobile-navigation"
            onClick={toggleMenu}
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
          <div className="academic-top-menu__inner" ref={academicMenuRef}>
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
          id="mobile-navigation"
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

          {isAuthenticated ? (
            <button type="button" onClick={signOut}>
              <LogOut size={17} />
              Sign out
            </button>
          ) : (
            <NavLink to="/login" onClick={closeMenu}>
              <UserRound size={17} />
              Login
            </NavLink>
          )}
        </nav>
      )}
    </header>
  );
}
