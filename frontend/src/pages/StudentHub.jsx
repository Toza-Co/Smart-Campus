import { Link } from "react-router-dom";
import {
  ArrowRight,
  BookOpen,
  Bot,
  CalendarDays,
  Clock,
  Compass,
  Layers3,
  MessageCircle,
  TrendingUp,
  UserRound,
} from "lucide-react";

import Card from "../components/ui/Card";
import { useAuth } from "../context/AuthContext";

const ACADEMIC_SHORTCUTS = [
  { label: "Dashboard", path: "/academic-companion", icon: TrendingUp },
  {
    label: "AI Assistant",
    path: "/academic-companion/assistant",
    icon: MessageCircle,
  },
  { label: "Courses", path: "/academic-companion/courses", icon: BookOpen },
  {
    label: "Deadlines",
    path: "/academic-companion/deadlines",
    icon: CalendarDays,
  },
];

const UPCOMING_MODULES = [
  {
    id: "campus-feature-2",
    title: "Smart Campus Feature 2",
    description:
      "Reserved placeholder for the second main Smart Campus module. Once ready, you will be able to launch it directly from here.",
    icon: Layers3,
  },
  {
    id: "campus-feature-3",
    title: "Smart Campus Feature 3",
    description:
      "Reserved placeholder for the third main Smart Campus module. Designed to connect alongside your Academic Companion workspace.",
    icon: Compass,
  },
];

export default function StudentHub() {
  const { studentId } = useAuth();

  return (
    <div className="student-hub">
      <div className="home-backdrop home-backdrop--subtle" aria-hidden="true" />

      {/* Signed-in Workspace Header */}
      <section className="hub-header" aria-labelledby="hub-welcome-title">
        <div className="hub-header__copy">
          <span className="home-hero__session-pill">
            <span className="home-hero__session-dot" aria-hidden="true" />
            Smart Campus Workspace · Student {studentId}
          </span>

          <h1 id="hub-welcome-title">
            Welcome back, <span>Student {studentId}</span>
          </h1>

          <p>
            Select one of the Smart Campus modules below or jump straight into
            your Academic Companion tools.
          </p>
        </div>

        <div className="hub-header__actions">
          <Link className="btn btn-primary" to="/academic-companion">
            Open Academic Dashboard
            <ArrowRight size={17} />
          </Link>

          <Link
            className="btn btn-outline"
            to="/academic-companion/assistant"
          >
            <MessageCircle size={17} />
            Ask NU Assistant
          </Link>

          <Link className="btn btn-outline" to="/profile">
            <UserRound size={17} />
            Profile
          </Link>
        </div>
      </section>

      {/* 3-Module Smart Campus Launcher */}
      <section className="hub-section" aria-labelledby="hub-modules-title">
        <div className="hub-section__head">
          <div>
            <span className="eyebrow">YOUR MODULES</span>
            <h2 id="hub-modules-title">Smart Campus Features</h2>
          </div>
          <span className="hub-section__count">1 of 3 active</span>
        </div>

        <div className="hub-modules-grid">
          {/* Feature 1: Active NU Academic Companion */}
          <Card className="hub-module hub-module--active">
            <div className="home-feature__top">
              <span className="home-feature__icon" aria-hidden="true">
                <Bot size={24} />
              </span>

              <span className="home-feature__badge home-feature__badge--live">
                <span className="home-feature__badge-dot" aria-hidden="true" />
                Active
              </span>
            </div>

            <h3>NU Academic Companion</h3>

            <p>
              Track your GPA and degree progress, ask NU Assistant policy
              questions in English or Arabic, plan courses, and monitor
              deadlines.
            </p>

            <div className="hub-module__shortcuts" aria-label="Academic Companion quick links">
              {ACADEMIC_SHORTCUTS.map(({ label, path, icon: Icon }) => (
                <Link key={path} to={path} className="hub-shortcut">
                  <Icon size={15} aria-hidden="true" />
                  {label}
                </Link>
              ))}
            </div>

            <Link
              className="btn btn-primary hub-module__cta"
              to="/academic-companion"
            >
              Open Academic Companion
              <ArrowRight size={16} />
            </Link>
          </Card>

          {/* Features 2 & 3: Upcoming Module Placeholders */}
          {UPCOMING_MODULES.map(({ id, title, description, icon: Icon }) => (
            <Card key={id} className="hub-module hub-module--placeholder">
              <div className="home-feature__top">
                <span
                  className="home-feature__icon home-feature__icon--muted"
                  aria-hidden="true"
                >
                  <Icon size={24} />
                </span>

                <span className="home-feature__badge home-feature__badge--soon">
                  Coming Soon
                </span>
              </div>

              <h3>{title}</h3>

              <p>{description}</p>

              <span className="home-feature__status">
                <Clock size={15} aria-hidden="true" />
                In development · Unlocks when ready
              </span>
            </Card>
          ))}
        </div>
      </section>
    </div>
  );
}
