// Fictional course data for UI demonstration only.
// Replace with verified university study-plan and schedule data.

export const student = {
  name: "NU Student",
  program: "Computer Science",
  currentGPA: 3.2,
  completedCredits: 78,
  requiredCredits: 132,
  completedCourses: [
    "CS101",
    "CS102",
    "CS201",
    "MATH101",
  ],
};

export const courses = [
  {
    id: "CS301",
    name: "Database Systems",
    credits: 3,
    category: "Core",
    difficulty: "Medium",
    prerequisites: ["CS201"],
    day: "Sunday",
    start: "10:00",
    end: "11:30",
    recommended: true,
  },
  {
    id: "CS302",
    name: "Software Engineering",
    credits: 3,
    category: "Core",
    difficulty: "Medium",
    prerequisites: ["CS201"],
    day: "Monday",
    start: "12:00",
    end: "13:30",
    recommended: true,
  },
  {
    id: "CS303",
    name: "Computer Networks",
    credits: 3,
    category: "Core",
    difficulty: "High",
    prerequisites: ["CS201"],
    day: "Tuesday",
    start: "10:00",
    end: "11:30",
    recommended: false,
  },
  {
    id: "CS304",
    name: "Artificial Intelligence",
    credits: 3,
    category: "Elective",
    difficulty: "High",
    prerequisites: ["CS302"],
    day: "Wednesday",
    start: "12:00",
    end: "13:30",
    recommended: false,
  },
  {
    id: "CS305",
    name: "Human Computer Interaction",
    credits: 3,
    category: "Elective",
    difficulty: "Low",
    prerequisites: ["CS102"],
    day: "Sunday",
    start: "10:00",
    end: "11:30",
    recommended: true,
  },
  {
    id: "MATH301",
    name: "Probability and Statistics",
    credits: 3,
    category: "Core",
    difficulty: "Medium",
    prerequisites: ["MATH101"],
    day: "Thursday",
    start: "09:00",
    end: "10:30",
    recommended: true,
  },
];

export const gradePoints = {
  "A": 4.0,
  "A-": 3.7,
  "B+": 3.3,
  "B": 3.0,
  "B-": 2.7,
  "C+": 2.3,
  "C": 2.0,
  "D": 1.0,
  "F": 0.0,
};

export const suggestedPlans = [
  {
    id: "balanced",
    title: "Balanced Semester",
    description: "A mixture of core courses and manageable workload.",
    courseIds: ["CS301", "CS302", "MATH301"],
  },
  {
    id: "lighter",
    title: "Lighter Workload",
    description: "A smaller course load for focused study.",
    courseIds: ["CS301", "MATH301"],
  },
  {
    id: "explore",
    title: "Explore Electives",
    description: "Include an elective alongside a core course.",
    courseIds: ["CS305", "CS302"],
  },
];