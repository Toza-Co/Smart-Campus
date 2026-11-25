import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Sparkles,
  RotateCcw,
} from "lucide-react";
import SmartPlanningWorkspace from "../components/SmartPlanningWorkspace";
import Card from "../../../components/ui/Card";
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

  

  const selectedCourses = courses.filter((course) =>
  selectedIds.includes(course.id)
);


  const projectedGPA = calculateProjectedGPA(
    selectedCourses,
    expectedGrades
  );

  const conflicts = findConflicts(selectedCourses);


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
      <SmartPlanningWorkspace
        courses={courses}
        selectedIds={selectedIds}
        onToggle={toggleCourse}
        isEligible={isEligible}
        conflicts={conflicts}
      />
      <section className="unified-gpa-section">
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
      </section>
    </div>
  );
}