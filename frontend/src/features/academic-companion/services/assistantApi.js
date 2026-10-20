export async function getAssistantResponse(message) {
  const text = message.toLowerCase();

  let reply = "";

  if (
    text.includes("gpa") ||
    text.includes("grade")
  ) {
    reply =
      "To explore your GPA, open Course Guidance and select courses with expected grades. The planner will calculate an illustrative projected GPA. Actual results depend on your university's grading and repeat policies.";
  } else if (
    text.includes("course") ||
    text.includes("semester") ||
    text.includes("prerequisite")
  ) {
    reply =
      "I can help you explore next-semester courses. Visit Course Guidance to compare sample courses, prerequisites, credits, and schedule conflicts. Actual eligibility must be checked against your verified transcript and study plan.";
  } else if (
    text.includes("internship") ||
    text.includes("training")
  ) {
    reply =
      "For internship planning, check the Internship Guidance page. You should confirm required hours, eligible internship types, registration courses, forms, and deadlines using official university sources.";
  } else if (
    text.includes("deadline") ||
    text.includes("drop") ||
    text.includes("registration")
  ) {
    reply =
      "You can review the Deadlines page for planning tasks. Official registration and add/drop dates have not been connected yet, so please verify dates through the university's published announcements.";
  } else if (
    text.includes("section") ||
    text.includes("schedule")
  ) {
    reply =
      "To explore section changes, review the Course Schedules page. In the full system, I will compare published sections, available alternatives, and timetable clashes before suggesting an option.";
  } else {
    reply =
      "I can help with academic planning, course recommendations, GPA scenarios, internships, deadlines, and university regulations. What would you like to explore?";
  }

  await new Promise((resolve) => setTimeout(resolve, 450));

  return {
    role: "assistant",
    content: reply,
    sources: [],
    demo: true,
  };
}