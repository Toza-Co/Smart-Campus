import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  ArrowUpRight,
  Bot,
  ChevronDown,
  Clock,
  Compass,
  FileText,
  Layers3,
  Sparkles,
} from "lucide-react";

import Card from "../components/ui/Card";

// What the robot says on the public landing page; clicking cycles lines.
const ROBOT_LINES = [
  "Hi! Welcome to Nile University's Smart Campus.",
  "Ask me about courses, GPA, or bylaws in English or العربية!",
  "My policy answers cite official Nile University documents.",
  "Sign in with your student ID to open your Smart Campus hub.",
  "Drag me sideways to spin me around!",
];

const DIZZY_LINES = [
  "Whoa... everything is spinning! 😵‍💫",
  "Easy! My graduation cap is about to fly off!",
  "Too fast! I think I see three Nile Universities...",
];

const PROMPT_STARTERS = [
  "Which courses should I take next semester?",
  "What are the credit load limits and add/drop rules?",
  "ما هي شروط العبء الدراسي والحذف والإضافة؟",
];

const PLATFORM_FEATURES = [
  {
    id: "academic-companion",
    title: "NU Academic Companion",
    status: "Available Now",
    live: true,
    icon: Bot,
    description:
      "AI academic guidance cited from official university bylaws, live GPA and degree progress tracking, course planning, and semester deadlines.",
    path: "/academic-companion",
    cta: "Sign in to explore",
  },
  {
    id: "campus-feature-2",
    title: "Smart Campus Feature 2",
    status: "Coming Soon",
    live: false,
    icon: Layers3,
    description:
      "Second core Smart Campus module currently in development. Built to integrate seamlessly into the same Nile University student platform.",
  },
  {
    id: "campus-feature-3",
    title: "Smart Campus Feature 3",
    status: "Coming Soon",
    live: false,
    icon: Compass,
    description:
      "Third core Smart Campus module currently in development. Expanding unified digital campus services for Nile University students.",
  },
];

// Staggered entrance (CSS, see home.scss; off for reduced motion).
const rise = (step) => ({ style: { "--rise-step": step } });

export default function LandingPage() {
  const navigate = useNavigate();
  const [line, setLine] = useState(0);
  const [dizzyBanner, setDizzyBanner] = useState(null);
  const dizzyIndexRef = useRef(0);

  // RobotCompanion fires "robot:poke" on click and "robot:dizzy" on fast spins.
  useEffect(() => {
    let dizzyTimer = null;

    const onPoke = () => {
      window.clearTimeout(dizzyTimer);
      setDizzyBanner(null);
      setLine((current) => (current + 1) % ROBOT_LINES.length);
    };

    const onDizzy = () => {
      window.clearTimeout(dizzyTimer);
      const index = dizzyIndexRef.current;
      dizzyIndexRef.current += 1;
      setDizzyBanner({
        id: index,
        text: DIZZY_LINES[index % DIZZY_LINES.length],
      });
      dizzyTimer = window.setTimeout(() => setDizzyBanner(null), 4000);
    };

    window.addEventListener("robot:poke", onPoke);
    window.addEventListener("robot:dizzy", onDizzy);
    return () => {
      window.clearTimeout(dizzyTimer);
      window.removeEventListener("robot:poke", onPoke);
      window.removeEventListener("robot:dizzy", onDizzy);
    };
  }, []);

  function openSuggestedPrompt(question) {
    navigate("/academic-companion/assistant", {
      state: { suggestedQuestion: question },
    });
  }

  return (
    <div className="shared-home">
      {/* Nile University campus, faded behind the upper page. */}
      <div className="home-backdrop" aria-hidden="true" />

      {/* Section 1: Public Hero + Waving 3D Robot */}
      <section className="home-hero">
        <div className="home-hero__text">
          <div className="home-rise home-hero__badges" {...rise(0)}>
            <span className="eyebrow home-hero__eyebrow">
              <Sparkles size={14} />
              NILE UNIVERSITY · SMART CAMPUS
            </span>
          </div>

          <h1 className="home-rise" {...rise(1)}>
            One Unified <span>Smart Campus</span> Platform
          </h1>

          <p className="home-rise" {...rise(2)}>
            Your central digital hub for Nile University student life — starting
            with the AI-powered Academic Companion, with two more core campus
            modules on the way.
          </p>

          <div className="home-rise home-hero__actions" {...rise(3)}>
            <Link className="btn btn-primary" to="/login">
              Sign In with Student ID
              <ArrowRight size={17} />
            </Link>

            <a className="btn btn-outline" href="#features">
              Explore Platform
              <ChevronDown size={17} />
            </a>
          </div>
        </div>

        <div className="home-hero__robot">
          <p className="home-bubble" aria-live="polite">
            <span
              className="home-bubble__text"
              key={dizzyBanner ? `dizzy-${dizzyBanner.id}` : `line-${line}`}
            >
              {dizzyBanner ? dizzyBanner.text : ROBOT_LINES[line]}
            </span>
          </p>

          {/* The robot (src/robot/RobotCompanion.jsx) flies into this box. */}
          <div className="home-hero__slot" data-robot-slot />

          <p className="home-hero__robot-hint" aria-hidden="true">
            Click to wave · Drag sideways to spin
          </p>
        </div>
      </section>

      {/* Section 2: The 3 Main Smart Campus Features */}
      <section
        id="features"
        className="home-section"
        aria-labelledby="home-features-title"
      >
        <div className="home-section__head">
          <span className="eyebrow">PLATFORM MODULES</span>
          <h2 id="home-features-title">
            Three core features built for campus life
          </h2>
          <p>
            Smart Campus brings Nile University student tools into one place.
            Start with the Academic Companion today as the next two modules roll
            out.
          </p>
        </div>

        <div className="home-features-grid">
          {PLATFORM_FEATURES.map(
            ({ id, title, status, live, icon: Icon, description, path, cta }) => (
              <Card
                key={id}
                className={`home-feature ${
                  live ? "home-feature--active" : "home-feature--placeholder"
                }`}
              >
                <div className="home-feature__top">
                  <span
                    className={`home-feature__icon ${
                      live ? "" : "home-feature__icon--muted"
                    }`}
                    aria-hidden="true"
                  >
                    <Icon size={24} />
                  </span>

                  <span
                    className={`home-feature__badge ${
                      live
                        ? "home-feature__badge--live"
                        : "home-feature__badge--soon"
                    }`}
                  >
                    {live && (
                      <span
                        className="home-feature__badge-dot"
                        aria-hidden="true"
                      />
                    )}
                    {status}
                  </span>
                </div>

                <h3>{title}</h3>

                <p>{description}</p>

                {live ? (
                  <Link className="text-link home-feature__link" to={path}>
                    {cta}
                    <ArrowRight size={16} />
                  </Link>
                ) : (
                  <span className="home-feature__status">
                    <Clock size={15} aria-hidden="true" />
                    In development · Planned module
                  </span>
                )}
              </Card>
            )
          )}
        </div>
      </section>

      {/* Section 3: Bilingual AI Assistant Spotlight */}
      <section
        className="home-spotlight"
        aria-labelledby="home-spotlight-title"
      >
        <div className="home-spotlight__content">
          <span className="home-spotlight__kicker">
            <Sparkles size={14} />
            ACADEMIC COMPANION · AI COPILOT
          </span>

          <h2 id="home-spotlight-title">
            Answers grounded in university regulations — in English or{" "}
            <span>العربية</span>
          </h2>

          <p>
            Ask about prerequisites, credit hour limits, add/drop rules, or
            academic standing. NU Assistant streams clear explanations with
            numbered citations linked to official Nile University documents.
          </p>

          <div className="home-spotlight__prompts">
            <span className="home-spotlight__prompt-label">
              Sign in to try a question:
            </span>

            <div className="home-spotlight__chips">
              {PROMPT_STARTERS.map((question) => (
                <button
                  key={question}
                  type="button"
                  className="home-prompt-chip"
                  onClick={() => openSuggestedPrompt(question)}
                >
                  <span dir="auto">{question}</span>
                  <ArrowUpRight size={16} aria-hidden="true" />
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="home-spotlight__preview" aria-hidden="true">
          <div className="home-preview__header">
            <span className="home-preview__avatar">
              <Bot size={16} />
            </span>
            <strong>NU Assistant</strong>
            <span className="home-preview__badge">Cited reply</span>
          </div>

          <div className="home-preview__user">
            Can I register for a credit overload next semester?
          </div>

          <div className="home-preview__assistant">
            Credit overload eligibility depends on your cumulative GPA and
            academic standing [1], and requires advisor approval during
            registration [2].
          </div>

          <div className="home-preview__sources">
            <span className="home-cite-chip">
              <FileText size={13} />
              [1] Undergraduate Bylaws
            </span>
            <span className="home-cite-chip">
              <FileText size={13} />
              [2] Registration Policy
            </span>
          </div>
        </div>
      </section>

      {/* Section 4: Closing Sign-In CTA */}
      <section className="home-cta" aria-labelledby="home-cta-title">
        <div className="home-cta__copy">
          <span className="eyebrow">GET STARTED</span>
          <h2 id="home-cta-title">Ready to enter your Smart Campus hub?</h2>
          <p>
            Sign in with your 9-digit Nile University student ID to access your
            workspace, dashboard, course planner, and AI assistant.
          </p>
        </div>

        <div className="home-cta__actions">
          <Link className="btn btn-primary" to="/login">
            Sign In with Student ID
            <ArrowRight size={17} />
          </Link>
        </div>
      </section>
    </div>
  );
}
