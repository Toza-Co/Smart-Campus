import {
  student,
  courses,
  gradePoints,
} from "../data/mockCourses";

export function getStudent() {
  return student;
}

export function getCourses() {
  return courses;
}

export function isEligible(course, completedCourses = student.completedCourses) {
  return course.prerequisites.every((prerequisite) =>
    completedCourses.includes(prerequisite)
  );
}

function toMinutes(time) {
  const [hours, minutes] = time.split(":").map(Number);
  return hours * 60 + minutes;
}

export function hasScheduleConflict(courseA, courseB) {
  if (courseA.day !== courseB.day) return false;

  return (
    toMinutes(courseA.start) < toMinutes(courseB.end) &&
    toMinutes(courseB.start) < toMinutes(courseA.end)
  );
}

export function findConflicts(selectedCourses) {
  const conflicts = [];

  for (let i = 0; i < selectedCourses.length; i++) {
    for (let j = i + 1; j < selectedCourses.length; j++) {
      if (hasScheduleConflict(selectedCourses[i], selectedCourses[j])) {
        conflicts.push([
          selectedCourses[i].id,
          selectedCourses[j].id,
        ]);
      }
    }
  }

  return conflicts;
}

export function calculateProjectedGPA(
  selectedCourses,
  expectedGrades,
  currentGPA = student.currentGPA,
  completedCredits = student.completedCredits
) {
  const newCredits = selectedCourses.reduce(
    (total, course) => total + course.credits,
    0
  );

  if (newCredits === 0) {
    return currentGPA;
  }

  const newGradePoints = selectedCourses.reduce(
    (total, course) => {
      const grade = expectedGrades[course.id] || "B";
      return total + gradePoints[grade] * course.credits;
    },
    0
  );

  const totalPoints =
    currentGPA * completedCredits + newGradePoints;

  return Number(
    (totalPoints / (completedCredits + newCredits)).toFixed(2)
  );
}