import AcademicHero from "../components/AcademicHero";
import { Link, useNavigate } from "react-router-dom";
import Reveal from "../components/Reveal";
import {
  Bot,
  ArrowRight,
  GraduationCap,
  BookOpen,
  BriefcaseBusiness,
  CalendarDays,
  TrendingUp,
  Sparkles,
  ClipboardList,
} from "lucide-react";
import AcademicInsights from "../components/AcademicInsights";

import Card from "../../../components/ui/Card";
import { student as sampleStudent } from "../data/mockCourses";
import { deadlines } from "../data/mockDeadlines";
import useDashboard from "../hooks/useDashboard";

const quickActions = [
  {
    title: "Course Guidance",
    description: "Explore course recommendations and GPA scenarios.",
    icon: BookOpen,
    path: "/academic-companion/courses",
  },
  {
    title: "Internship Guidance",
    description: "Explore requirements, forms, and next steps.",
    icon: BriefcaseBusiness,
    path: "/academic-companion/internships",
  },
  {
    title: "Deadlines",
    description: "Track important academic planning tasks.",
    icon: CalendarDays,
    path: "/academic-companion/deadlines",
  },
];

const suggestedQuestions = [
  "Which courses should I take next semester?",
  "How can I improve my GPA?",
  "What are the internship requirements?",
];


export default function AcademicDashboard() {
  const navigate = useNavigate();
  const { data: dashboard, loading, error } = useDashboard();

  // Live numbers from GET /students/me/dashboard when signed in; otherwise the
  // sample student. Response shape: summary.{cumulative_gpa, credits_earned,
  // credits_in_progress} and degree_progress.{available, total_earned_credits,
  // total_required_credits} (degree_progress.available is false when no plan
  // is loaded for the student's program).
  const summary = dashboard?.summary ?? {};
  const degree = dashboard?.degree_progress;
  const hasDegreePlan = Boolean(
    degree?.available && Number(degree.total_required_credits) > 0
  );
  const inProgressCredits = Number(summary.credits_in_progress) || 0;

  const student = dashboard
    ? {
        ...sampleStudent,
        name: null,
        currentGPA: summary.cumulative_gpa ?? null,
        completedCredits: Number(summary.credits_earned) || 0,
        requiredCredits: hasDegreePlan
          ? Number(degree.total_required_credits)
          : null,
      }
    : sampleStudent;

  // With a degree plan, progress counts only credits that meet a requirement.
  const progress = dashboard
    ? hasDegreePlan
      ? Math.min(
          100,
          Math.round(
            (Number(degree.total_earned_credits) /
              Number(degree.total_required_credits)) *
              100
          )
        )
      : null
    : Math.min(
        100,
        Math.round((student.completedCredits / student.requiredCredits) * 100)
      );
  const gpaText =
    student.currentGPA == null ? "N/A" : student.currentGPA.toFixed(2);

  return (
    <div className="academic-page dashboard-page">
      {/* New animated hero */}
      <AcademicHero />

      {/* Welcome heading */}
      <Reveal delay={0.1}>
        <div className="page-heading">
          <div>
            <p className="eyebrow">ACADEMIC COMPANION</p>
            <h1>Welcome back{student.name ? `, ${student.name}` : ""} 👋</h1>
            <p>Your personalized academic planning workspace.</p>
          </div>

          <span className="demo-tag">
            {loading
              ? "Loading your data…"
              : dashboard
                ? "Live student data"
                : "Sample student data"}
          </span>
        </div>
      </Reveal>
      {error && (
        <p role="alert" className="planner-notice">
          Couldn&apos;t load your academic data ({error.message}). Showing
          sample data.
        </p>
      )}
      <AcademicInsights student={student} deadlines={deadlines} />
      {/* Animated statistics cards */}
      <Reveal delay={0.1}>
        <div className="stats-grid">
          <Card className="stat-card ac-interactive-card">
            <div className="stat-icon blue">
              <TrendingUp size={23} />
            </div>

            <span>Current GPA</span>
            <strong>{gpaText}</strong>
            <small>
              {dashboard ? "Cumulative GPA · 4.0 scale" : "Illustrative GPA · 4.0 scale"}
            </small>
          </Card>

          <Card className="stat-card ac-interactive-card">
            <div className="stat-icon teal">
              <GraduationCap size={23} />
            </div>

            <span>Completed Credits</span>
            <strong>{student.completedCredits}</strong>
            <small>
              {student.requiredCredits != null
                ? `of ${student.requiredCredits} ${dashboard ? "credits" : "sample credits"}`
                : "credits earned"}
              {dashboard && inProgressCredits > 0
                ? ` · ${inProgressCredits} in progress`
                : ""}
            </small>
          </Card>

          <Card className="stat-card ac-interactive-card">
            <div className="stat-icon purple">
              <ClipboardList size={23} />
            </div>

            <span>Degree Progress</span>
            <strong>{progress == null ? "N/A" : `${progress}%`}</strong>

            <div className="progress-track">
              <div style={{ width: `${progress ?? 0}%` }} />
            </div>
            {progress == null && (
              <small>No degree plan is loaded for your program yet.</small>
            )}
          </Card>
        </div>
      </Reveal>

      {/* Main dashboard content */}
      <div className="dashboard-grid">
        <section>
          {/* Academic tools */}
          <Reveal delay={0.15}>
            <div className="section-heading">
              <h2>Explore Academic Tools</h2>
              <span>Choose where to begin</span>
            </div>

            <div className="quick-actions-grid">
              {quickActions.map(
                ({ title, description, icon: Icon, path }) => (
                  <Link
                    key={title}
                    to={path}
                    className="quick-action-card ac-interactive-card"
                  >
                    <div className="quick-action-icon">
                      <Icon size={24} />
                    </div>

                    <h3>{title}</h3>
                    <p>{description}</p>

                    <span className="quick-action-link">
                      Explore <ArrowRight size={16} />
                    </span>
                  </Link>
                )
              )}
            </div>
          </Reveal>

          {/* Suggested AI questions */}
          <Reveal delay={0.2}>
            <Card className="suggested-questions ac-interactive-card">
              <div className="section-heading">
                <h2>Ask NU Assistant</h2>
                <Bot size={24} color="#087BF5" />
              </div>

              <p>
                Not sure what to ask? Try one of these questions.
              </p>

              <div className="question-list">
                {suggestedQuestions.map((question) => (
                  <button
                    key={question}
                    onClick={() =>
                      navigate("/academic-companion/assistant", {
                        state: { suggestedQuestion: question },
                      })
                    }
                  >
                    <span>{question}</span>
                    <ArrowRight size={16} />
                  </button>
                ))}
              </div>
            </Card>
          </Reveal>
        </section>

        <aside>
          {/* Planning reminders */}
          <Reveal delay={0.2}>
            <Card className="deadline-widget ac-interactive-card">
              <div className="section-heading">
                <h2>Planning Reminders</h2>
                <CalendarDays size={21} color="#087BF5" />
              </div>

              {deadlines.map((deadline) => (
                <div key={deadline.id} className="deadline-item">
                  <div className="deadline-dot" />

                  <div>
                    <h4>{deadline.title}</h4>
                    <p>{deadline.date}</p>
                    <small>{deadline.category}</small>
                  </div>
                </div>
              ))}

              <Link
                className="text-link"
                to="/academic-companion/deadlines"
              >
                View all reminders <ArrowRight size={16} />
              </Link>
            </Card>
          </Reveal>

          {/* Academic planning tip */}
          <Reveal delay={0.3}>
            <Card className="tip-card ac-interactive-card">
              <div className="tip-icon">
                <Sparkles size={22} />
              </div>

              <h3>Academic Planning Tip</h3>

              <p>
                Before selecting courses, review prerequisites,
                workload, and schedule conflicts together.
              </p>

              <Link to="/academic-companion/courses">
                Open Course Planner →
              </Link>
            </Card>
          </Reveal>
        </aside>
      </div>
    </div>
  );
}
