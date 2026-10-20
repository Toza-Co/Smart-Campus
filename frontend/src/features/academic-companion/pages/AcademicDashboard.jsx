import { Link, useNavigate } from "react-router-dom";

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

import Card from "../../../components/ui/Card";
import { student } from "../data/mockCourses";
import { deadlines } from "../data/mockDeadlines";

const quickActions = [
  {
    title: "Course Guidance",
    description: "Explore course recommendations and GPA scenarios.",
    icon: BookOpen,
    path: "/academic-companion/courses",
  },
  {
    title: "Study Plan",
    description: "Review your degree progress and remaining courses.",
    icon: GraduationCap,
    path: "/academic-companion/study-plan",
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

  const progress = Math.round(
    (student.completedCredits / student.requiredCredits) * 100
  );

  return (
    <div className="academic-page dashboard-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ACADEMIC COMPANION</p>
          <h1>Welcome back, {student.name} 👋</h1>
          <p>Your personalized academic planning workspace.</p>
        </div>

        <span className="demo-tag">Sample student data</span>
      </div>

      <section className="academic-hero">
        <div className="hero-content">
          <span className="hero-kicker">
            <Sparkles size={16} />
            YOUR AI ACADEMIC GUIDE
          </span>

          <h2>Plan smarter. Study confidently.</h2>

          <p>
            Explore courses, compare GPA scenarios, understand
            internship requirements, and ask academic questions
            in one place.
          </p>

          <Link
            className="hero-button"
            to="/academic-companion/assistant"
          >
            <Bot size={20} />
            Ask NU Assistant
            <ArrowRight size={18} />
          </Link>
        </div>

        <div className="hero-illustration">
          <div className="robot-circle">
            <Bot size={84} strokeWidth={1.4} />
          </div>
          <div className="floating-note">
            <Sparkles size={16} />
            Here to help!
          </div>
        </div>
      </section>

      <div className="stats-grid">
        <Card className="stat-card">
          <div className="stat-icon blue">
            <TrendingUp size={23} />
          </div>

          <span>Current GPA</span>
          <strong>{student.currentGPA.toFixed(2)}</strong>
          <small>Illustrative GPA · 4.0 scale</small>
        </Card>

        <Card className="stat-card">
          <div className="stat-icon teal">
            <GraduationCap size={23} />
          </div>

          <span>Completed Credits</span>
          <strong>{student.completedCredits}</strong>
          <small>of {student.requiredCredits} sample credits</small>
        </Card>

        <Card className="stat-card">
          <div className="stat-icon purple">
            <ClipboardList size={23} />
          </div>

          <span>Degree Progress</span>
          <strong>{progress}%</strong>

          <div className="progress-track">
            <div style={{ width: `${progress}%` }} />
          </div>
        </Card>
      </div>

      <div className="dashboard-grid">
        <section>
          <div className="section-heading">
            <h2>Explore Academic Tools</h2>
            <span>Choose where to begin</span>
          </div>

          <div className="quick-actions-grid">
            {quickActions.map(({ title, description, icon: Icon, path }) => (
              <Link key={title} to={path} className="quick-action-card">
                <div className="quick-action-icon">
                  <Icon size={24} />
                </div>

                <h3>{title}</h3>
                <p>{description}</p>

                <span className="quick-action-link">
                  Explore <ArrowRight size={16} />
                </span>
              </Link>
            ))}
          </div>

          <Card className="suggested-questions">
            <div className="section-heading">
              <h2>Ask NU Assistant</h2>
              <Bot size={24} color="#087BF5" />
            </div>

            <p>Not sure what to ask? Try one of these questions.</p>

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
        </section>

        <aside>
          <Card className="deadline-widget">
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

          <Card className="tip-card">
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
        </aside>
      </div>
    </div>
  );
}