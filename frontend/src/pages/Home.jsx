import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Bot, Layers3, MessageCircle, Sparkles } from "lucide-react";

import Card from "../components/ui/Card";
import "../styles/home.scss";

// What the robot says; clicking it moves to the next line.
const ROBOT_LINES = [
  "Hi! I'm your NU Assistant.",
  "Ask me about courses, GPA, internships or deadlines.",
  "Open the Academic Companion and I'll come along.",
  "Drag me sideways to spin me around!",
];

// Staggered entrance (CSS, see home.scss; off for reduced motion).
const rise = (step) => ({ style: { "--rise-step": step } });

export default function Home() {
  const [line, setLine] = useState(0);

  // RobotCompanion fires "robot:poke" when the robot is clicked here.
  useEffect(() => {
    const next = () => setLine((current) => (current + 1) % ROBOT_LINES.length);
    window.addEventListener("robot:poke", next);
    return () => window.removeEventListener("robot:poke", next);
  }, []);

  return (
    <div className="shared-home">
      {/* Nile University campus, faded behind the whole page. */}
      <div className="home-backdrop" aria-hidden="true" />

      <section className="home-hero">
        <div className="home-hero__text">
          <span className="home-rise eyebrow home-hero__eyebrow" {...rise(0)}>
            <Sparkles size={14} />
            STUDENT PLATFORM · NILE UNIVERSITY
          </span>

          <h1 className="home-rise" {...rise(1)}>
            Welcome to the <span>Smart Campus</span>
          </h1>

          <p className="home-rise" {...rise(2)}>
            One shared platform for university student services,
            academic support, and future team features.
          </p>

          <div className="home-rise home-hero__actions" {...rise(3)}>
            <Link className="btn btn-primary" to="/academic-companion">
              Open Academic Companion
              <ArrowRight size={17} />
            </Link>

            <Link className="btn btn-outline" to="/academic-companion/assistant">
              <MessageCircle size={17} />
              Ask NU Assistant
            </Link>
          </div>
        </div>

        <div className="home-hero__robot">
          {/* The robot (src/robot/RobotCompanion.jsx) flies into this box. */}
          <div className="home-hero__slot" data-robot-slot />

          <p className="home-bubble" aria-live="polite" key={line}>
            {ROBOT_LINES[line]}
          </p>
        </div>
      </section>

      <h2 className="home-section-title">Explore Features</h2>

      <div className="info-grid home-features">
        <Card className="home-feature">
          <span className="home-feature__icon">
            <Bot size={28} />
          </span>

          <h2>NU Academic Companion</h2>

          <p>
            AI academic guidance, course planning, GPA scenarios,
            internships, and academic resources.
          </p>

          <Link className="btn btn-primary" to="/academic-companion">
            Open Academic Companion
            <ArrowRight size={17} />
          </Link>
        </Card>

        <Card className="home-feature">
          <span className="home-feature__icon">
            <Layers3 size={28} />
          </span>
          <h2>Other Project Features</h2>
          <p>
            Additional features developed by your teammates
            will appear here.
          </p>
        </Card>
      </div>
    </div>
  );
}
