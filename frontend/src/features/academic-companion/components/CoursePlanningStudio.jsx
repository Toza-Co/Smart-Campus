
import { useState } from "react";
import { motion } from "motion/react";
import {
  GitBranch,
  GripVertical,
  CalendarRange,
  RotateCcw,
  CheckCircle2,
} from "lucide-react";

const demoCourses = [
  {
    id: "CS201",
    name: "Data Structures",
    credits: 3,
    prerequisites: ["CS101"],
  },
  {
    id: "CS301",
    name: "Database Systems",
    credits: 3,
    prerequisites: ["CS201"],
  },
  {
    id: "CS302",
    name: "Software Engineering",
    credits: 3,
    prerequisites: ["CS201"],
  },
  {
    id: "CS303",
    name: "Artificial Intelligence",
    credits: 3,
    prerequisites: ["CS201", "MATH201"],
  },
];

const days = [
  { id: "sun", title: "Sunday" },
  { id: "mon", title: "Monday" },
  { id: "tue", title: "Tuesday" },
  { id: "wed", title: "Wednesday" },
  { id: "thu", title: "Thursday" },
];

export default function CoursePlanningStudio() {
  const [focused, setFocused] = useState(demoCourses[1].id);
  const [placements, setPlacements] = useState({});

  const selectedCourse =
    demoCourses.find((course) => course.id === focused) ||
    demoCourses[0];

  const scheduledIds = new Set(Object.values(placements));

  const credits = [...scheduledIds].reduce((total, id) => {
    const course = demoCourses.find((item) => item.id === id);
    return total + (course?.credits || 0);
  }, 0);

  function moveCourse(courseId, dayId) {
    if (!courseId) {
      setPlacements((previous) => {
        const next = { ...previous };
        delete next[dayId];
        return next;
      });
      return;
    }

    if (!demoCourses.some((course) => course.id === courseId)) {
      return;
    }

    setPlacements((previous) => {
      const next = { ...previous };

      // A course can be placed on only one day.
      for (const day of Object.keys(next)) {
        if (next[day] === courseId) delete next[day];
      }

      next[dayId] = courseId;
      return next;
    });
  }

  function onDrop(event, dayId) {
    event.preventDefault();
    const courseId = event.dataTransfer.getData("text/plain");
    moveCourse(courseId, dayId);
  }

  return (
    <section className="xp-course-studio">
      <div className="xp-section-heading">
        <div>
          <span className="xp-section-eyebrow">
            <CalendarRange size={17} />
            INTERACTIVE PLANNING
          </span>
          <h2>Design your next semester.</h2>
          <p>
            Explore prerequisite relationships and organize
            your courses visually.
          </p>
        </div>

        <span className="xp-demo-pill">Illustrative data</span>
      </div>

      <div className="xp-studio-grid">
        <div className="xp-panel">
          <div className="xp-panel__heading">
            <GitBranch size={20} />
            <h3>Prerequisite Explorer</h3>
          </div>

          <div className="xp-course-picker">
            {demoCourses.map((course) => (
              <button
                key={course.id}
                type="button"
                className={
                  focused === course.id
                    ? "xp-course-choice is-active"
                    : "xp-course-choice"
                }
                onClick={() => setFocused(course.id)}
              >
                <span>{course.id}</span>
                <small>{course.name}</small>
              </button>
            ))}
          </div>

          <motion.div
            key={focused}
            className="xp-prerequisite"
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
          >
            <span className="xp-prerequisite__label">
              REQUIRED BEFORE
            </span>

            <div className="xp-prerequisite__nodes">
              {selectedCourse.prerequisites.map((code) => (
                <span className="xp-node xp-node--before" key={code}>
                  {code}
                </span>
              ))}

              <span className="xp-node__arrow">↓</span>

              <div className="xp-node xp-node--current">
                <CheckCircle2 size={17} />
                {selectedCourse.id}
              </div>
            </div>

            <strong>{selectedCourse.name}</strong>
            <p>
              These are example prerequisite relationships.
              Connect official study-plan data before using
              them for academic decisions.
            </p>
          </motion.div>
        </div>

        <div className="xp-panel">
          <div className="xp-panel__heading xp-panel__heading--split">
            <div>
              <CalendarRange size={20} />
              <h3>Weekly Planning Board</h3>
            </div>

            <button
              type="button"
              className="xp-reset"
              onClick={() => setPlacements({})}
            >
              <RotateCcw size={15} />
              Reset
            </button>
          </div>

          <div className="xp-planner-summary">
            <strong>{scheduledIds.size} courses</strong>
            <span>{credits} illustrative credits</span>
          </div>

          <div className="xp-draggable-courses">
            {demoCourses.map((course) => (
              <div
                key={course.id}
                className="xp-draggable"
                draggable
                onDragStart={(event) =>
                  event.dataTransfer.setData(
                    "text/plain",
                    course.id
                  )
                }
              >
                <GripVertical size={16} />
                <span>{course.id}</span>
              </div>
            ))}
          </div>

          <div className="xp-week">
            {days.map((day) => {
              const assigned = demoCourses.find(
                (course) => course.id === placements[day.id]
              );

              return (
                <div
                  key={day.id}
                  className="xp-day"
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => onDrop(event, day.id)}
                >
                  <strong>{day.title}</strong>

                  {assigned ? (
                    <div className="xp-day__course">
                      <span>{assigned.id}</span>
                      <small>{assigned.name}</small>
                    </div>
                  ) : (
                    <span className="xp-day__empty">
                      Drop a course here
                    </span>
                  )}

                  <select
                    aria-label={`Select course for ${day.title}`}
                    value={placements[day.id] || ""}
                    onChange={(event) =>
                      moveCourse(event.target.value, day.id)
                    }
                  >
                    <option value="">No course</option>
                    {demoCourses.map((course) => (
                      <option key={course.id} value={course.id}>
                        {course.id} — {course.name}
                      </option>
                    ))}
                  </select>
                </div>
              );
            })}
          </div>

          <p className="xp-planner-note">
            This is a visual planning demo, not an official
            university timetable. Real scheduling will need
            section times, duration, and conflict detection.
          </p>
        </div>
      </div>
    </section>
  );
}
