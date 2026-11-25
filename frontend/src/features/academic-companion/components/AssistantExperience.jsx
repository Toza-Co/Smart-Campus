
import { motion, useReducedMotion } from "motion/react";
import {
  BrainCircuit,
  Sparkles,
  BookOpen,
  CalendarDays,
  GraduationCap,
  ArrowUpRight,
} from "lucide-react";

const suggestions = [
  {
    title: "Build my semester",
    question: "Help me build a balanced semester schedule.",
    Icon: CalendarDays,
  },
  {
    title: "Improve my GPA",
    question: "How can I improve my GPA next semester?",
    Icon: GraduationCap,
  },
  {
    title: "Choose my courses",
    question: "Which courses should I take next semester?",
    Icon: BookOpen,
  },
];

export default function AssistantExperience({ onAsk }) {
  const reduceMotion = useReducedMotion();

  return (
    <section className="xp-assistant">
      <div className="xp-assistant__content">
        <span className="xp-kicker">
          <Sparkles size={15} />
          YOUR PERSONAL ACADEMIC COPILOT
        </span>

        <h1>
          Think bigger.
          <span> Plan smarter.</span>
        </h1>

        <p>
          Explore courses, academic planning, prerequisites,
          and internships through one intelligent workspace.
        </p>

        <div className="xp-assistant__availability">
          <span className="xp-pulse" />
          Academic guidance assistant
        </div>
      </div>

      <div className="xp-assistant__visual" aria-hidden="true">
        <div className="xp-orbit xp-orbit--outer" />
        <div className="xp-orbit xp-orbit--inner" />

        <motion.div
          className="xp-orb"
          animate={
            reduceMotion
              ? {}
              : {
                  y: [0, -12, 0],
                  rotate: [0, 4, 0],
                }
          }
          transition={{
            duration: 5,
            repeat: Infinity,
            ease: "easeInOut",
          }}
        >
          <BrainCircuit size={58} strokeWidth={1.3} />
        </motion.div>

        <div className="xp-orbit-icon xp-orbit-icon--a">
          <BookOpen size={21} />
        </div>

        <div className="xp-orbit-icon xp-orbit-icon--b">
          <GraduationCap size={21} />
        </div>

        <div className="xp-orbit-icon xp-orbit-icon--c">
          <CalendarDays size={21} />
        </div>
      </div>

      <div className="xp-suggestions">
        {suggestions.map(({ title, question, Icon }, index) => (
          <motion.button
            type="button"
            key={title}
            className="xp-suggestion"
            onClick={() => onAsk?.(question)}
            disabled={!onAsk}
            initial={reduceMotion ? false : { opacity: 0, y: 18 }}
            whileInView={{ opacity: 1, y: 0 }}
            viewport={{ once: true }}
            transition={{ delay: index * 0.09 }}
            whileHover={reduceMotion ? {} : { y: -5 }}
            whileTap={reduceMotion ? {} : { scale: 0.98 }}
          >
            <span className="xp-suggestion__icon">
              <Icon size={19} />
            </span>

            <span className="xp-suggestion__text">
              <strong>{title}</strong>
              <small>{question}</small>
            </span>

            <ArrowUpRight size={18} />
          </motion.button>
        ))}
      </div>
    </section>
  );
}
