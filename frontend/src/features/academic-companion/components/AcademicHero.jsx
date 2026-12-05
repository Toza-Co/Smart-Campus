import { motion, useReducedMotion } from "motion/react";
import { Link } from "react-router-dom";
import {
  Sparkles,
  GraduationCap,
  BrainCircuit,
  BookOpenCheck,
  CalendarDays,
  ArrowUpRight,
} from "lucide-react";

export default function AcademicHero() {
  const reduceMotion = useReducedMotion();

  const entrance = (delay = 0) =>
    reduceMotion
      ? {}
      : {
          initial: { opacity: 0, y: 24 },
          animate: { opacity: 1, y: 0 },
          transition: {
            duration: 0.65,
            delay,
            ease: "easeOut",
          },
        };

  return (
    <section className="ac-hero">
      <div className="ac-hero__glow ac-hero__glow--one" />
      <div className="ac-hero__glow ac-hero__glow--two" />
      <div className="ac-hero__grid" />

      <div className="ac-hero__content">
        <motion.div
          className="ac-hero__eyebrow"
          {...entrance(0)}
        >
          <Sparkles size={15} />
          Your intelligent academic companion
        </motion.div>

        <motion.h1 {...entrance(0.1)}>
          Your academic journey,
          <span> made smarter.</span>
        </motion.h1>

        <motion.p {...entrance(0.2)}>
          Plan your courses, explore your study plan,
          track your progress, and get personalized
          academic guidance—all in one place.
        </motion.p>

        <motion.div
          className="ac-hero__actions"
          {...entrance(0.3)}
        >
          <Link
            to="/academic-companion/assistant"
            className="ac-hero__button ac-hero__button--primary"
          >
            <Sparkles size={18} />
            Ask AI Assistant
            <ArrowUpRight size={17} />
          </Link>

          <Link
            to="/academic-companion/courses"
            className="ac-hero__button ac-hero__button--secondary"
          >
            Explore Courses
          </Link>
        </motion.div>

        <motion.div
          className="ac-hero__caption"
          {...entrance(0.4)}
        >
          <span className="ac-hero__status-dot" />
          Designed to help you plan with confidence
        </motion.div>
      </div>

      <motion.div
        className="ac-hero__visual"
        {...entrance(0.25)}
        aria-hidden="true"
      >
        <div className="ac-orbit">
          <div className="ac-orbit__ring ac-orbit__ring--outer" />
          <div className="ac-orbit__ring ac-orbit__ring--inner" />

          <div className="ac-orbit__core">
            <GraduationCap size={45} strokeWidth={1.5} />
            <span>Academic AI</span>
          </div>

          <div className="ac-orbit__item ac-orbit__item--one">
            <BrainCircuit size={23} />
          </div>

          <div className="ac-orbit__item ac-orbit__item--two">
            <BookOpenCheck size={23} />
          </div>

          <div className="ac-orbit__item ac-orbit__item--three">
            <CalendarDays size={23} />
          </div>

          <div className="ac-orbit__floating-card ac-orbit__floating-card--top">
            <span className="ac-orbit__card-icon">✦</span>
            <div>
              <strong>Smarter planning</strong>
              <small>Personalized guidance</small>
            </div>
          </div>

          <div className="ac-orbit__floating-card ac-orbit__floating-card--bottom">
            <span className="ac-orbit__card-icon">✓</span>
            <div>
              <strong>Stay on track</strong>
              <small>Courses & deadlines</small>
            </div>
          </div>
        </div>
      </motion.div>
    </section>
  );
}