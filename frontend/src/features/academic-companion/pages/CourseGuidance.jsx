import { useMemo, useState } from "react";
import {
  Search,
  SlidersHorizontal,
  GraduationCap,
  AlertTriangle,
  CheckCircle2,
  Sparkles,
  RotateCcw,
} from "lucide-react";

import Card from "../../../components/ui/Card";
import CourseCard from "../components/CourseCard";
import GPAChart from "../components/GPAChart";

import {
  student,
  courses,
  gradePoints,
  suggestedPlans,
} from "../data/mockCourses";

import {
  isEligible,
  findConflicts,
  calculateProjectedGPA,
} from "../services/academicApi";

export default function CourseGuidance() {
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("All");

  const [selectedIds, setSelectedIds] = useState([
    "CS301",
    "CS302",
    "MATH301",
  ]);

  const [expectedGrades, setExpectedGrades] = useState({
    CS301: "A",
    CS302: "B+",
    MATH301: "A-",
  });

  const [activePlan, setActivePlan] = useState("balanced");

  const filteredCourses = useMemo(() => {
    return courses.filter((course) => {
      const matchesSearch =
        course.name.toLowerCase().includes(search.toLowerCase()) ||
        course.id.toLowerCase().includes(search.toLowerCase());

      const matchesCategory =
        category === "All" || course.category === category;

      return matchesSearch && matchesCategory;
    });
  }, [search, category]);

  const selectedCourses = useMemo(
    () => courses.filter((course) => selectedIds.includes(course.id)),
    [selectedIds]
  );

  const totalCredits = selectedCourses.reduce(
    (sum, course) => sum + course.credits,
    0
  );

  const projectedGPA = calculateProjectedGPA(
    selectedCourses,
    expectedGrades
  );

  const conflicts = findConflicts(selectedCourses);

  const ineligibleSelected = selectedCourses.filter(
    (course) => !isEligible(course)
  );

  function toggleCourse(courseId) {
    setActivePlan("");

    setSelectedIds((previous) =>
      previous.includes(courseId)
        ? previous.filter((id) => id !== courseId)
        : [...previous, courseId]
    );
  }

  function applyPlan(plan) {
    setActivePlan(plan.id);
    setSelectedIds(plan.courseIds);
  }

  function resetPlanner() {
    setSelectedIds([]);
    setExpectedGrades({});
    setActivePlan("");
    setSearch("");
    setCategory("All");
  }

  const gpaDifference = Number(
    (projectedGPA - student.currentGPA).toFixed(2)
  );

  return (
    <div className="academic-page course-guidance-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">SMART ACADEMIC PLANNING</p>
          <h1>Course Guidance</h1>

          <p>
            Explore course combinations, check prerequisites, and
            compare projected GPA scenarios.
          </p>
        </div>

        <button className="btn btn-outline" onClick={resetPlanner}>
          <RotateCcw size={17} />
          Reset Planner
        </button>
      </div>

      <div className="planner-notice">
        <AlertTriangle size={20} />

        <p>
          This is an illustrative planning tool, not an official
          course registration system. Course eligibility, schedules,
          GPA calculations, and degree rules must be verified.
        </p>
      </div>

      <section className="plans-section">
        <div className="section-heading">
          <div>
            <h2>Suggested Course Combinations</h2>
            <p>Try different example semester plans.</p>
          </div>

          <Sparkles color="#087BF5" size={23} />
        </div>

        <div className="plan-options">
          {suggestedPlans.map((plan) => (
            <button
              key={plan.id}
              onClick={() => applyPlan(plan)}
              className={`plan-option ${
                activePlan === plan.id ? "active" : ""
              }`}
            >
              <h3>{plan.title}</h3>
              <p>{plan.description}</p>

              <span>
                {plan.courseIds.length} courses
                {activePlan === plan.id && (
                  <CheckCircle2 size={18} />
                )}
              </span>
            </button>
          ))}
        </div>
      </section>

      <div className="planner-layout">
        <section className="course-catalog">
          <div className="section-heading">
            <div>
              <h2>Available Demo Courses</h2>
              <p>Select courses to build your semester.</p>
            </div>

            <span className="result-count">
              {filteredCourses.length} courses
            </span>
          </div>

          <div className="course-filters">
            <div className="search-field">
              <Search size={19} />

              <input
                type="search"
                placeholder="Search by course name or code..."
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>

            <div className="filter-select">
              <SlidersHorizontal size={18} />

              <select
                value={category}
                onChange={(event) => setCategory(event.target.value)}
                aria-label="Filter by course category"
              >
                <option value="All">All Courses</option>
                <option value="Core">Core Courses</option>
                <option value="Elective">Electives</option>
              </select>
            </div>
          </div>

          <div className="course-grid">
            {filteredCourses.map((course) => (
              <CourseCard
                key={course.id}
                course={course}
                eligible={isEligible(course)}
                selected={selectedIds.includes(course.id)}
                onToggle={toggleCourse}
              />
            ))}
          </div>

          {filteredCourses.length === 0 && (
            <Card>
              <p>No courses match your search.</p>
            </Card>
          )}
        </section>

        <aside className="planner-summary">
          <Card className="semester-card">
            <div className="section-heading">
              <h2>My Semester Plan</h2>
              <GraduationCap size={22} color="#087BF5" />
            </div>

            <div className="semester-stats">
              <div>
                <strong>{selectedCourses.length}</strong>
                <span>Courses</span>
              </div>

              <div>
                <strong>{totalCredits}</strong>
                <span>Credits</span>
              </div>
            </div>

            {selectedCourses.length === 0 ? (
              <p className="muted">
                Select courses to build your semester plan.
              </p>
            ) : (
              <div className="selected-course-list">
                {selectedCourses.map((course) => (
                  <div key={course.id} className="selected-course">
                    <div>
                      <strong>{course.id}</strong>
                      <small>{course.name}</small>
                    </div>

                    <button
                      onClick={() => toggleCourse(course.id)}
                      aria-label={`Remove ${course.name}`}
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            {conflicts.length > 0 && (
              <div className="conflict-alert">
                <AlertTriangle size={18} />

                <div>
                  <strong>Schedule Conflict</strong>

                  {conflicts.map(([first, second]) => (
                    <p key={`${first}-${second}`}>
                      {first} overlaps with {second}.
                    </p>
                  ))}
                </div>
              </div>
            )}

            {ineligibleSelected.length > 0 && (
              <div className="conflict-alert">
                <AlertTriangle size={18} />
                Some selected courses have missing prerequisites.
              </div>
            )}
          </Card>

          <Card className="gpa-analysis-card">
            <div className="section-heading">
              <h2>GPA Scenario</h2>
              <span className="demo-label">Estimate</span>
            </div>

            <p className="muted">
              Choose the grade you expect in each selected course.
            </p>

            <div className="grade-selectors">
              {selectedCourses.map((course) => (
                <label key={course.id}>
                  <span>{course.id}</span>

                  <select
                    value={expectedGrades[course.id] || "B"}
                    onChange={(event) =>
                      setExpectedGrades((previous) => ({
                        ...previous,
                        [course.id]: event.target.value,
                      }))
                    }
                  >
                    {Object.keys(gradePoints).map((grade) => (
                      <option key={grade} value={grade}>
                        {grade}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>

            <GPAChart
              currentGPA={student.currentGPA}
              projectedGPA={projectedGPA}
            />

            <div className="gpa-results">
              <div>
                <span>Current GPA</span>
                <strong>{student.currentGPA.toFixed(2)}</strong>
              </div>

              <div>
                <span>Projected GPA</span>
                <strong>{projectedGPA.toFixed(2)}</strong>
              </div>
            </div>

            <div
              className={`gpa-change ${
                gpaDifference >= 0 ? "positive" : "negative"
              }`}
            >
              {gpaDifference > 0 ? "+" : ""}
              {gpaDifference.toFixed(2)} GPA change
            </div>

            <p className="gpa-disclaimer">
              Simplified cumulative GPA projection. Actual results
              depend on verified grades, credit rules, and
              university policies.
            </p>
          </Card>
        </aside>
      </div>
    </div>
  );
}