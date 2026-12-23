import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  Award,
  BookOpen,
  CalendarDays,
  Check,
  Copy,
  GraduationCap,
  LogOut,
  MessageCircle,
  Moon,
  RefreshCw,
  Sun,
  TrendingUp,
} from "lucide-react";

import Card from "../components/ui/Card";
import { useAuth } from "../context/AuthContext";
import { apiRequest } from "../services/api";
import { setTheme, useTheme } from "../theme/theme";
import "../styles/profile.scss";

const SEASON_LABELS = {
  SPRG: "Spring",
  SPRING: "Spring",
  SUMMER: "Summer",
  FALL: "Fall",
};

function formatTerm(termId) {
  if (!termId) return null;
  const match = /^(\d{4})([A-Z]+)$/i.exec(termId.trim());
  if (!match) return termId;
  const season = SEASON_LABELS[match[2].toUpperCase()] || match[2];
  return `${season} ${match[1]}`;
}

function formatCredits(value) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const num = Number(value);
  return Number.isInteger(num) ? String(num) : num.toFixed(1);
}

export default function Profile() {
  const { studentId, logout } = useAuth();
  const navigate = useNavigate();
  const theme = useTheme();

  const [fetchState, setFetchState] = useState({
    studentId: null,
    data: null,
    error: false,
  });
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!studentId) return undefined;
    let ignore = false;

    apiRequest("/students/me/dashboard")
      .then((data) => {
        if (!ignore) {
          setFetchState({ studentId, data, error: false });
        }
      })
      .catch(() => {
        if (!ignore) {
          setFetchState({ studentId, data: null, error: true });
        }
      });

    return () => {
      ignore = true;
    };
  }, [studentId]);

  const loading = Boolean(studentId) && fetchState.studentId !== studentId;
  const dashboard = fetchState.studentId === studentId ? fetchState.data : null;
  const loadError = fetchState.studentId === studentId && fetchState.error;

  async function handleCopyId() {
    if (!studentId || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(studentId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard permission unavailable */
    }
  }

  function handleSwitchAccount() {
    logout();
    navigate("/login", { replace: true });
  }

  const student = dashboard?.student;
  const summary = dashboard?.summary;
  const progress = dashboard?.degree_progress;
  const currentCourses = dashboard?.current_courses ?? [];
  const latestTerm = formatTerm(dashboard?.current_term);

  const gpaDisplay =
    summary?.cumulative_gpa != null
      ? Number(summary.cumulative_gpa).toFixed(2)
      : "—";

  const requiredCredits = progress?.available
    ? progress.total_required_credits
    : null;
  const earnedForPlan = progress?.available
    ? progress.total_earned_credits
    : null;
  const completionPct =
    requiredCredits && earnedForPlan != null
      ? Math.min(100, Math.round((earnedForPlan / requiredCredits) * 100))
      : null;

  const academicSubtitle = [student?.curriculum, student?.department]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="profile-page">
      {/* Hero Banner */}
      <section className="profile-hero" aria-labelledby="profile-heading">
        <div className="profile-hero__identity">
          <span className="profile-hero__avatar" aria-hidden="true">
            <GraduationCap size={34} />
          </span>

          <div className="profile-hero__text">
            <div className="profile-hero__badges">
              <span className="profile-hero__pill">
                <span className="profile-hero__dot" aria-hidden="true" />
                Active Session
              </span>

              {latestTerm && (
                <span className="profile-hero__pill">{latestTerm}</span>
              )}
            </div>

            <h1 id="profile-heading">Student {studentId}</h1>

            <p>
              {academicSubtitle ||
                "Nile University Smart Campus student profile"}
            </p>
          </div>
        </div>

        <div className="profile-hero__actions">
          <Link className="btn btn-primary" to="/academic-companion">
            Academic Dashboard
            <ArrowRight size={16} />
          </Link>

          <button type="button" className="btn btn-outline" onClick={logout}>
            <LogOut size={16} />
            Sign out
          </button>
        </div>
      </section>

      {/* Academic Snapshot KPIs */}
      <section className="profile-stats" aria-label="Academic snapshot">
        <Card className="profile-stat">
          <div className="profile-stat__top">
            <span>Cumulative GPA</span>
            <span className="profile-stat__icon" aria-hidden="true">
              <TrendingUp size={17} />
            </span>
          </div>
          <div className="profile-stat__value">
            {loading ? <span className="profile-skeleton" /> : gpaDisplay}
          </div>
          <span className="profile-stat__sub">4.00 scale</span>
        </Card>

        <Card className="profile-stat">
          <div className="profile-stat__top">
            <span>Credits Earned</span>
            <span className="profile-stat__icon" aria-hidden="true">
              <Award size={17} />
            </span>
          </div>
          <div className="profile-stat__value">
            {loading ? (
              <span className="profile-skeleton" />
            ) : (
              formatCredits(summary?.credits_earned)
            )}
          </div>
          <span className="profile-stat__sub">
            {completionPct != null
              ? `${completionPct}% of ${formatCredits(requiredCredits)} cr plan`
              : `${formatCredits(summary?.credits_attempted)} attempted`}
          </span>
        </Card>

        <Card className="profile-stat">
          <div className="profile-stat__top">
            <span>In Progress</span>
            <span className="profile-stat__icon" aria-hidden="true">
              <BookOpen size={17} />
            </span>
          </div>
          <div className="profile-stat__value">
            {loading ? (
              <span className="profile-skeleton" />
            ) : (
              `${formatCredits(summary?.credits_in_progress)} cr`
            )}
          </div>
          <span className="profile-stat__sub">
            {currentCourses.length > 0
              ? `${currentCourses.length} registered course${
                  currentCourses.length === 1 ? "" : "s"
                }`
              : "No active courses loaded"}
          </span>
        </Card>

        <Card className="profile-stat">
          <div className="profile-stat__top">
            <span>Latest Term</span>
            <span className="profile-stat__icon" aria-hidden="true">
              <CalendarDays size={17} />
            </span>
          </div>
          <div className="profile-stat__value">
            {loading ? (
              <span className="profile-skeleton" />
            ) : (
              latestTerm || "—"
            )}
          </div>
          <span className="profile-stat__sub">
            {progress?.catalog_year
              ? `Catalog ${progress.catalog_year}`
              : "Academic record"}
          </span>
        </Card>
      </section>

      {/* Two-Column Details + Preferences */}
      <div className="profile-grid">
        {/* Academic Details Card */}
        <Card className="profile-card">
          <div className="profile-card__head">
            <div>
              <h2>Academic Identity</h2>
              <p>Details linked to your current Nile University student ID.</p>
            </div>
          </div>

          <dl className="profile-details">
            <div className="profile-detail">
              <dt>Student ID</dt>
              <dd className="profile-detail__id-row">
                <span>{studentId}</span>
                <button
                  type="button"
                  className="profile-copy-btn"
                  onClick={handleCopyId}
                  aria-label="Copy student ID"
                >
                  {copied ? <Check size={13} /> : <Copy size={13} />}
                  {copied ? "Copied" : "Copy"}
                </button>
              </dd>
            </div>

            <div className="profile-detail">
              <dt>Institution</dt>
              <dd>Nile University</dd>
            </div>

            <div className="profile-detail">
              <dt>Curriculum / Program</dt>
              <dd>{student?.curriculum || (loading ? "Loading…" : "—")}</dd>
            </div>

            <div className="profile-detail">
              <dt>Department</dt>
              <dd>{student?.department || (loading ? "Loading…" : "—")}</dd>
            </div>

            <div className="profile-detail">
              <dt>Program Code</dt>
              <dd>
                {progress?.program_code || (loading ? "Loading…" : "—")}
              </dd>
            </div>

            <div className="profile-detail">
              <dt>Catalog Year</dt>
              <dd>
                {progress?.catalog_year || (loading ? "Loading…" : "—")}
              </dd>
            </div>
          </dl>

          {completionPct != null && (
            <div className="profile-progress">
              <div className="profile-progress__labels">
                <strong>Degree Plan Progress</strong>
                <span>
                  {formatCredits(earnedForPlan)} /{" "}
                  {formatCredits(requiredCredits)} credits ({completionPct}%)
                </span>
              </div>
              <div
                className="profile-progress__track"
                role="progressbar"
                aria-valuenow={completionPct}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="Degree plan completion"
              >
                <div
                  className="profile-progress__fill"
                  style={{ width: `${completionPct}%` }}
                />
              </div>
            </div>
          )}

          {loadError && (
            <p className="profile-notice">
              Live academic details could not be loaded right now. You can still
              manage your session and appearance settings here.
            </p>
          )}

          <Link
            className="text-link profile-card__link"
            to="/academic-companion"
          >
            Open full Academic Dashboard
            <ArrowRight size={15} />
          </Link>
        </Card>

        {/* Right Side Column: Preferences + Active Courses */}
        <div className="profile-side">
          <Card className="profile-card">
            <div className="profile-card__head">
              <div>
                <h2>Preferences & Session</h2>
                <p>Customize how Smart Campus looks and manage your sign-in.</p>
              </div>
            </div>

            <div className="profile-pref-row">
              <div className="profile-pref-row__info">
                <strong>Appearance</strong>
                <span>Choose Light or Dark theme</span>
              </div>

              <div
                className="profile-theme-group"
                role="group"
                aria-label="Theme preference"
              >
                <button
                  type="button"
                  className={`profile-theme-btn ${
                    theme === "light" ? "is-active" : ""
                  }`}
                  aria-pressed={theme === "light"}
                  onClick={() => setTheme("light")}
                >
                  <Sun size={14} aria-hidden="true" />
                  Light
                </button>

                <button
                  type="button"
                  className={`profile-theme-btn ${
                    theme === "dark" ? "is-active" : ""
                  }`}
                  aria-pressed={theme === "dark"}
                  onClick={() => setTheme("dark")}
                >
                  <Moon size={14} aria-hidden="true" />
                  Dark
                </button>
              </div>
            </div>

            <div className="profile-session-actions">
              <button
                type="button"
                className="btn btn-outline"
                onClick={handleSwitchAccount}
              >
                <RefreshCw size={15} />
                Switch Student ID
              </button>

              <button
                type="button"
                className="btn btn-outline"
                onClick={logout}
              >
                <LogOut size={15} />
                Sign out
              </button>
            </div>
          </Card>

          {currentCourses.length > 0 && (
            <Card className="profile-card">
              <div className="profile-card__head">
                <div>
                  <h2>Current Enrollment</h2>
                  <p>Courses currently in progress on your record.</p>
                </div>
              </div>

              <ul className="profile-courses">
                {currentCourses.map((course) => (
                  <li key={course.course_code} className="profile-course">
                    <div className="profile-course__main">
                      <strong>{course.course_code}</strong>
                      <span>{course.title || "Registered course"}</span>
                    </div>
                    <span className="profile-course__cr">
                      {formatCredits(course.credits)} cr
                    </span>
                  </li>
                ))}
              </ul>

              <Link
                className="text-link profile-card__link"
                to="/academic-companion/assistant"
              >
                <MessageCircle size={15} />
                Ask NU Assistant about my courses
                <ArrowRight size={15} />
              </Link>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
