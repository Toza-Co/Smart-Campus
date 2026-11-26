
import { useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  GitBranch,
  GripVertical,
  Plus,
  X,
  CheckCircle2,
  AlertTriangle,
  GraduationCap,
  ArrowDown,
  Sparkles,
} from "lucide-react";

export default function SmartPlanningWorkspace({
  courses,
  selectedIds,
  onToggle,
  isEligible,
  conflicts = [],
}) {
  const [focusedId, setFocusedId] = useState(
    courses[0]?.id || ""
  );
  const [dragOver, setDragOver] = useState(false);
  const reduceMotion = useReducedMotion();

  const selectedCourses = courses.filter((course) =>
    selectedIds.includes(course.id)
  );

  const focusedCourse =
    courses.find((course) => course.id === focusedId) ||
    courses[0];

  const totalCredits = selectedCourses.reduce(
    (sum, course) => sum + Number(course.credits || 0),
    0
  );

  const availableCourses = courses.filter(
    (course) =>
      !selectedIds.includes(course.id) && isEligible(course)
  );

  function addCourse(courseId) {
    const course = courses.find((item) => item.id === courseId);

    if (!course) return;
    if (selectedIds.includes(courseId)) return;
    if (!isEligible(course)) return;

    onToggle(courseId);
  }

  function removeCourse(courseId) {
    if (selectedIds.includes(courseId)) {
      onToggle(courseId);
    }
  }

  function handleDrop(event) {
    event.preventDefault();
    setDragOver(false);

    const courseId = event.dataTransfer.getData("text/plain");

    addCourse(courseId);
  }

  function getPrerequisites(course) {
    const value =
      course?.prerequisites ?? course?.prereqs ?? [];

    if (!Array.isArray(value)) return [];

    return value.map((item) =>
      typeof item === "string"
        ? item
        : item.id ?? item.code ?? "Unknown"
    );
  }

  if (!courses.length) {
    return null;
  }

  return (
    <section className="sp-workspace">
      <div className="sp-heading">
        <div>
          <span className="sp-eyebrow">
            <Sparkles size={16} />
            INTERACTIVE ACADEMIC PLANNING
          </span>

          <h2>Design your ideal semester</h2>

          <p>
            Explore prerequisites, choose eligible courses,
            and create a personalized semester plan.
          </p>
        </div>

        <div className="sp-heading-badge">
          <GraduationCap size={18} />
          Smart Planner
        </div>
      </div>

      <div className="sp-workspace-grid">
        {/* LEFT: Prerequisite explorer */}
        <div className="sp-panel">
          <div className="sp-panel-title">
            <GitBranch size={21} />
            <div>
              <h3>Prerequisite Explorer</h3>
              <p>Select a course to explore its requirements.</p>
            </div>
          </div>

          <label
            className="sp-field-label"
            htmlFor="sp-course-focus"
          >
            Explore a course
          </label>

          <select
            id="sp-course-focus"
            className="sp-course-select"
            value={focusedCourse.id}
            onChange={(event) =>
              setFocusedId(event.target.value)
            }
          >
            {courses.map((course) => (
              <option key={course.id} value={course.id}>
                {course.id} — {course.name}
              </option>
            ))}
          </select>

          <motion.div
            key={focusedCourse.id}
            className="sp-prerequisite-map"
            initial={
              reduceMotion ? false : { opacity: 0, y: 12 }
            }
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
          >
            <span className="sp-map-caption">
              COURSE REQUIREMENTS
            </span>

            <div className="sp-prerequisite-nodes">
              {getPrerequisites(focusedCourse).length ? (
                getPrerequisites(focusedCourse).map((code) => (
                  <span
                    className="sp-prerequisite-node"
                    key={code}
                  >
                    {code}
                  </span>
                ))
              ) : (
                <span className="sp-prerequisite-empty">
                  No prerequisites listed
                </span>
              )}
            </div>

            <ArrowDown
              className="sp-prerequisite-arrow"
              size={24}
            />

            <div className="sp-current-node">
              <GraduationCap size={19} />
              <div>
                <strong>{focusedCourse.id}</strong>
                <small>{focusedCourse.name}</small>
              </div>
            </div>
          </motion.div>

          <div
            className={`sp-eligibility ${
              isEligible(focusedCourse)
                ? "is-eligible"
                : "is-ineligible"
            }`}
          >
            {isEligible(focusedCourse) ? (
              <>
                <CheckCircle2 size={19} />
                <span>
                  Eligible according to current demo rules
                </span>
              </>
            ) : (
              <>
                <AlertTriangle size={19} />
                <span>
                  Prerequisites need to be reviewed
                </span>
              </>
            )}
          </div>

          <button
            type="button"
            className="sp-add-button"
            onClick={() => addCourse(focusedCourse.id)}
            disabled={
              !isEligible(focusedCourse) ||
              selectedIds.includes(focusedCourse.id)
            }
          >
            {selectedIds.includes(focusedCourse.id) ? (
              <>
                <CheckCircle2 size={18} />
                Already in your plan
              </>
            ) : (
              <>
                <Plus size={18} />
                Add to Semester
              </>
            )}
          </button>
        </div>

        {/* RIGHT: Interactive planner */}
        <div className="sp-panel sp-planner-panel">
          <div className="sp-panel-title">
            <GraduationCap size={21} />

            <div>
              <h3>My Semester Workspace</h3>
              <p>Build your plan using eligible courses.</p>
            </div>
          </div>

          <div className="sp-plan-metrics">
            <div>
              <strong>{selectedCourses.length}</strong>
              <span>Selected Courses</span>
            </div>

            <div>
              <strong>{totalCredits}</strong>
              <span>Total Credits</span>
            </div>

            <div>
              <strong>{conflicts.length}</strong>
              <span>Schedule Conflicts</span>
            </div>
          </div>

          <div className="sp-available-heading">
            <strong>Eligible courses</strong>
            <span>Drag or click to add</span>
          </div>

          <div className="sp-course-tray">
            {availableCourses.length === 0 ? (
              <p className="sp-empty-text">
                No additional eligible courses available.
              </p>
            ) : (
              availableCourses.map((course) => (
                <div
                  key={course.id}
                  className="sp-course-chip"
                  draggable
                  onDragStart={(event) =>
                    event.dataTransfer.setData(
                      "text/plain",
                      course.id
                    )
                  }
                >
                  <GripVertical size={15} />

                  <div>
                    <strong>{course.id}</strong>
                    <small>{course.credits} credits</small>
                  </div>

                  <button
                    type="button"
                    onClick={() => addCourse(course.id)}
                    aria-label={`Add ${course.name}`}
                  >
                    <Plus size={17} />
                  </button>
                </div>
              ))
            )}
          </div>

          <div
            className={`sp-drop-zone ${
              dragOver ? "is-dragging-over" : ""
            }`}
            onDragOver={(event) => {
              event.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={handleDrop}
          >
            <div className="sp-drop-heading">
              <strong>Your semester plan</strong>
              <span>
                {selectedCourses.length} selected
              </span>
            </div>

            {selectedCourses.length === 0 ? (
              <div className="sp-empty-plan">
                <GraduationCap size={36} />
                <p>Start building your semester.</p>
                <small>
                  Drag a course here or click its plus button.
                </small>
              </div>
            ) : (
              <div className="sp-selected-list">
                {selectedCourses.map((course) => (
                  <motion.div
                    layout={!reduceMotion}
                    key={course.id}
                    className="sp-selected-course"
                  >
                    <div className="sp-selected-course-icon">
                      <CheckCircle2 size={19} />
                    </div>

                    <div>
                      <strong>{course.id}</strong>
                      <small>{course.name}</small>
                    </div>

                    <span className="sp-credit-label">
                      {course.credits} CR
                    </span>

                    <button
                      type="button"
                      onClick={() => removeCourse(course.id)}
                      aria-label={`Remove ${course.name}`}
                    >
                      <X size={17} />
                    </button>
                  </motion.div>
                ))}
              </div>
            )}
          </div>

          {conflicts.length > 0 && (
            <div className="sp-conflict-message">
              <AlertTriangle size={18} />
              <span>
                Your selected courses have {conflicts.length}{" "}
                detected schedule conflict(s). Review the
                schedule information below.
              </span>
            </div>
          )}
        </div>
      </div>

      <p className="sp-disclaimer">
        Planning prototype: eligibility and conflicts are
        calculated using the current sample course data.
        Verify official university rules and available sections.
      </p>
    </section>
  );
}
