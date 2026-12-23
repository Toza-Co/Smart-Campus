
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
  const { isAuthenticated, studentId, logout } = useAuth();

  // Both mobile menus stay open only on the page where they were opened, so any
  // navigation (links, back button, redirects) closes them automatically.
  const [menuOpenedAt, setMenuOpenedAt] = useState(null);
  const [subnavOpenedAt, setSubnavOpenedAt] = useState(null);
  const subnavRef = useRef(null);

  const mobileOpen = menuOpenedAt === location.pathname;
  const subnavOpen = subnavOpenedAt === location.pathname;

  const closeAllMenus = () => {
    setMenuOpenedAt(null);
    setSubnavOpenedAt(null);
  };
  const toggleMenu = () => {
    setSubnavOpenedAt(null);
    setMenuOpenedAt(mobileOpen ? null : location.pathname);
  };
  const toggleSubnav = () => {
    setMenuOpenedAt(null);
    setSubnavOpenedAt(subnavOpen ? null : location.pathname);
  };

  useEffect(() => {
    if (!mobileOpen && !subnavOpen) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        setMenuOpenedAt(null);
        setSubnavOpenedAt(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen, subnavOpen]);

  useEffect(() => {
    if (!subnavOpen) return undefined;
    const onPointerDown = (event) => {
      if (subnavRef.current && !subnavRef.current.contains(event.target)) {
        setSubnavOpenedAt(null);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [subnavOpen]);

  const signOut = () => {
    closeAllMenus();
    // Signed-out visitors on protected pages are sent to /login by RequireAuth.
    logout();
  };

  const isAcademic = location.pathname.startsWith(
    "/academic-companion"
  );

  const activeAcademic =
    academicLinks.find(({ path, end }) =>
      end
        ? location.pathname === path
        : location.pathname === path ||
          location.pathname.startsWith(`${path}/`)
    ) || { label: "Academic Companion", icon: Home };
  const ActiveAcademicIcon = activeAcademic.icon;

  return (
    <header className="top-navbar">
      <div className="top-navbar__inner">
        {/* Logo */}
        <Link
          to="/"
          className="top-navbar__brand"
          onClick={closeAllMenus}
        >
          <span className="top-navbar__logo">
            <GraduationCap size={25} />
          </span>

          <span className="top-navbar__brand-text">
            <strong>Smart Campus</strong>
            <small>Nile University</small>
          </span>
        </Link>

        {/* Desktop navigation (shown only when signed in; brand logo already links to /) */}
        {isAuthenticated && (
          <nav className="top-navbar__links" aria-label="Main navigation">
            <NavLink to="/" end>
              Home
            </NavLink>

            <NavLink to="/profile">
              Profile
            </NavLink>
          </nav>
        )}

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

      {/* Academic Companion sub-navbar: horizontal bar on desktop, dropdown on mobile */}
      {isAuthenticated && isAcademic && (
        <nav
          className="top-navbar__subnav"
          aria-label="Academic Companion navigation"
        >
          <div className="top-navbar__subnav-inner">
            {academicLinks.map(({ label, path, icon: Icon, end }) => (
              <NavLink
                key={path}
                to={path}
                end={end}
                onClick={closeAllMenus}
              >
                <Icon size={16} aria-hidden="true" />
                {label}
              </NavLink>
            ))}
          </div>

          <div className="top-navbar__subnav-mobile" ref={subnavRef}>
            <button
              type="button"
              className="top-navbar__subnav-trigger"
              aria-expanded={subnavOpen}
              aria-controls="academic-mobile-nav"
              onClick={toggleSubnav}
            >
              <span className="top-navbar__subnav-current">
                <ActiveAcademicIcon size={17} aria-hidden="true" />
                {activeAcademic.label}
              </span>

              <span className="top-navbar__subnav-meta">
                <span>Sections</span>
                <ChevronDown
                  size={17}
                  className={subnavOpen ? "is-open" : ""}
                  aria-hidden="true"
                />
              </span>
            </button>

            {subnavOpen && (
              <div
                id="academic-mobile-nav"
                className="top-navbar__subnav-dropdown"
              >
                {academicLinks.map(({ label, path, icon: Icon, end }) => (
                  <NavLink
                    key={path}
                    to={path}
                    end={end}
                    onClick={closeAllMenus}
                  >
                    <Icon size={17} aria-hidden="true" />
                    {label}
                  </NavLink>
                ))}
              </div>
            )}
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
          <NavLink to="/" end onClick={closeAllMenus}>
            Home
          </NavLink>

          {isAuthenticated && (
            <NavLink to="/profile" onClick={closeAllMenus}>
              Profile
            </NavLink>
          )}

          {isAuthenticated ? (
            <button type="button" onClick={signOut}>
              <LogOut size={17} />
              Sign out
            </button>
          ) : (
            <NavLink to="/login" onClick={closeAllMenus}>
              <UserRound size={17} />
              Login
            </NavLink>
          )}
        </nav>
      )}
    </header>
  );
}
