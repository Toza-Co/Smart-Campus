
import { useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  CalendarClock,
  GraduationCap,
  TrendingUp,
  Sparkles,
} from "lucide-react";

const gradeOptions = {
  A: 4,
  "B+": 3.3,
  B: 3,
  C: 2,
};

function getDaysRemaining(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return null;
  }

  const parsed = new Date(`${value}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return null;

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  return Math.round(
    (parsed.getTime() - today.getTime()) / 86400000
  );
}

export default function AcademicInsights({
  student,
  deadlines = [],
}) {
  const [targetGrade, setTargetGrade] = useState("A");
  const reduceMotion = useReducedMotion();

  const required = Math.max(
    1,
    Number(student?.requiredCredits) || 132
  );

  const completed = Math.min(
    required,
    Math.max(0, Number(student?.completedCredits) || 0)
  );

  const currentGPA = Math.max(
    0,
    Math.min(4, Number(student?.currentGPA) || 0)
  );

  const percent = Math.round((completed / required) * 100);
  const remaining = required - completed;

  // Demo assumption: completed credits are GPA-bearing.
  const semesterCredits = 15;
  const projected = (
    (currentGPA * completed +
      gradeOptions[targetGrade] * semesterCredits) /
    (completed + semesterCredits)
  );

  const chartData = [
    { name: "Current", gpa: Number(currentGPA.toFixed(2)) },
    { name: "Projected", gpa: Number(projected.toFixed(2)) },
  ];

  const radius = 76;
  const circumference = 2 * Math.PI * radius;
  const strokeOffset = circumference * (1 - percent / 100);

  return (
    <section className="xp-insights">
      <div className="xp-section-heading">
        <div>
          <span className="xp-section-eyebrow">
            <Sparkles size={17} />
            STUDENT INTELLIGENCE
          </span>
          <h2>Your journey, in perspective.</h2>
          <p>
            A visual snapshot of progress, future scenarios,
            and upcoming planning milestones.
          </p>
        </div>
      </div>

      <div className="xp-insights-grid">
        <motion.div
          className="xp-panel xp-progress-panel"
          initial={reduceMotion ? false : { opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
        >
          <div className="xp-panel__heading">
            <GraduationCap size={20} />
            <h3>Degree Progress</h3>
          </div>

          <div className="xp-progress-ring">
            <svg viewBox="0 0 220 220" role="img"
              aria-label={`${percent}% degree credits completed`}>
              <defs>
                <linearGradient
                  id="xp-ring-gradient"
                  x1="0%"
                  y1="0%"
                  x2="100%"
                  y2="100%"
                >
                  <stop offset="0%" stopColor="#086cf4" />
                  <stop offset="100%" stopColor="#4dd3fa" />
                </linearGradient>
              </defs>

              <circle
                cx="110"
                cy="110"
                r={radius}
                fill="none"
                className="xp-ring-track"
                strokeWidth="15"
              />

              <motion.circle
                cx="110"
                cy="110"
                r={radius}
                fill="none"
                stroke="url(#xp-ring-gradient)"
                strokeWidth="15"
                strokeLinecap="round"
                strokeDasharray={circumference}
                initial={{
                  strokeDashoffset: reduceMotion
                    ? strokeOffset
                    : circumference,
                }}
                whileInView={{
                  strokeDashoffset: strokeOffset,
                }}
                viewport={{ once: true }}
                transition={{ duration: 1.5, ease: "easeOut" }}
                transform="rotate(-90 110 110)"
              />

              <text
                x="110"
                y="108"
                textAnchor="middle"
                className="xp-ring-value"
              >
                {percent}%
              </text>

              <text
                x="110"
                y="134"
                textAnchor="middle"
                className="xp-ring-label"
              >
                completed
              </text>
            </svg>
          </div>

          <div className="xp-progress-stats">
            <div>
              <strong>{completed}</strong>
              <span>Credits earned</span>
            </div>
            <div>
              <strong>{remaining}</strong>
              <span>Credits remaining</span>
            </div>
          </div>
        </motion.div>

        <motion.div
          className="xp-panel xp-gpa-panel"
          initial={reduceMotion ? false : { opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
          transition={{ delay: 0.1 }}
        >
          <div className="xp-panel__heading">
            <TrendingUp size={20} />
            <h3>GPA Scenario Lab</h3>
          </div>

          <p>
            Explore how an illustrative 15-credit semester
            could affect your cumulative GPA.
          </p>

          <div className="xp-gpa-toolbar">
            <div>
              <small>Current GPA</small>
              <strong>{currentGPA.toFixed(2)}</strong>
            </div>

            <div>
              <label htmlFor="xp-target-grade">
                Expected grade
              </label>
              <select
                id="xp-target-grade"
                value={targetGrade}
                onChange={(event) =>
                  setTargetGrade(event.target.value)
                }
              >
                {Object.keys(gradeOptions).map((grade) => (
                  <option key={grade} value={grade}>
                    {grade}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <small>Projected GPA</small>
              <strong className="xp-blue">
                {projected.toFixed(2)}
              </strong>
            </div>
          </div>

          <div className="xp-chart" role="img"
            aria-label={`Current GPA ${currentGPA.toFixed(2)}, projected GPA ${projected.toFixed(2)}`}>
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={chartData}>
                <defs>
                  <linearGradient id="xp-area" x1="0" y1="0" x2="0" y2="1">
                    <stop
                      offset="0%"
                      stopColor="#1475f6"
                      stopOpacity={0.28}
                    />
                    <stop
                      offset="100%"
                      stopColor="#1475f6"
                      stopOpacity={0}
                    />
                  </linearGradient>
                </defs>

                <CartesianGrid
                  stroke="#eaf0f8"
                  vertical={false}
                />
                <XAxis dataKey="name" />
                <YAxis domain={[0, 4]} />
                <Tooltip />
                <Area
                  type="linear"
                  dataKey="gpa"
                  stroke="#1475f6"
                  strokeWidth={3}
                  fill="url(#xp-area)"
                  isAnimationActive={!reduceMotion}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>

          <small className="xp-footnote">
            Demo estimate only. Replace with official
            GPA-bearing credits and grading rules.
          </small>
        </motion.div>

        <motion.div
          className="xp-panel xp-deadlines-panel"
          initial={reduceMotion ? false : { opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
          transition={{ delay: 0.2 }}
        >
          <div className="xp-panel__heading">
            <CalendarClock size={20} />
            <h3>Deadline Radar</h3>
          </div>

          <div className="xp-radar-list">
            {deadlines.length === 0 ? (
              <p>No deadlines have been added yet.</p>
            ) : (
              deadlines.slice(0, 4).map((deadline, index) => {
                const days = getDaysRemaining(deadline.date);

                return (
                  <div
                    className="xp-radar-item"
                    key={deadline.id ?? index}
                  >
                    <div>
                      <strong>{deadline.title}</strong>
                      <small>
                        {deadline.date || "Date not confirmed"}
                      </small>
                    </div>

                    <span className="xp-radar-count">
                      {days === null
                        ? "TBA"
                        : days < 0
                          ? "Passed"
                          : days === 0
                            ? "Today"
                            : `${days}d`}
                    </span>
                  </div>
                );
              })
            )}
          </div>
        </motion.div>
      </div>
    </section>
  );
}
