import { Link } from "react-router-dom";
import { Bot, ArrowRight, Layers3 } from "lucide-react";

import Card from "../components/ui/Card";

export default function Home() {
  return (
    <div className="shared-home">
      <section className="main-hero">
        <span className="eyebrow">STUDENT PLATFORM</span>

        <h1>Welcome to the University Companion</h1>

        <p>
          One shared platform for university student services,
          academic support, and future team features.
        </p>
      </section>

      <h2>Explore Features</h2>

      <div className="info-grid">
        <Card>
          <Bot size={34} color="#087BF5" />

          <h2>NU Academic Companion</h2>

          <p>
            AI academic guidance, course planning, GPA scenarios,
            internships, and academic resources.
          </p>

          <Link
            className="btn btn-primary"
            to="/academic-companion"
          >
            Open Academic Companion
            <ArrowRight size={17} />
          </Link>
        </Card>

        <Card>
          <Layers3 size={34} color="#087BF5" />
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