import {
  BookOpen,
  Clock3,
  CheckCircle2,
  LockKeyhole,
  Plus,
  Minus,
} from "lucide-react";

export default function CourseCard({
  course,
  eligible,
  selected,
  onToggle,
}) {
  return (
    <div className={`course-card ${selected ? "selected" : ""}`}>
      <div className="course-card-top">
        <span className="course-code">{course.id}</span>

        <span className={`difficulty difficulty-${course.difficulty.toLowerCase()}`}>
          {course.difficulty} workload
        </span>
      </div>

      <h3>{course.name}</h3>

      <div className="course-details">
        <span>
          <BookOpen size={15} />
          {course.credits} Credits
        </span>

        <span>
          <Clock3 size={15} />
          {course.day}, {course.start}
        </span>
      </div>

      <p className="prerequisite-text">
        Prerequisites:{" "}
        {course.prerequisites.length
          ? course.prerequisites.join(", ")
          : "None"}
      </p>

      <div className="course-card-bottom">
        <span className={eligible ? "eligible" : "not-eligible"}>
          {eligible ? (
            <CheckCircle2 size={16} />
          ) : (
            <LockKeyhole size={16} />
          )}

          {eligible ? "Demo eligible" : "Prerequisite missing"}
        </span>

        <button
          className={`course-toggle ${selected ? "remove" : ""}`}
          disabled={!eligible}
          onClick={() => onToggle(course.id)}
        >
          {selected ? <Minus size={16} /> : <Plus size={16} />}
          {selected ? "Remove" : "Add"}
        </button>
      </div>
    </div>
  );
}