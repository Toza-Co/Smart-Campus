import { apiRequest } from "../../../services/api";

/** GET /api/v1/students/me/dashboard (needs the X-Student-Id identity header). */
export function getDashboard() {
  return apiRequest("/students/me/dashboard");
}

/** GET /api/v1/students/me/eligible-courses */
export function getEligibleCourses({
  includeConditional = true,
  inPlanOnly = false,
} = {}) {
  const params = new URLSearchParams({
    include_conditional: String(includeConditional),
    in_plan_only: String(inPlanOnly),
  });
  return apiRequest(`/students/me/eligible-courses?${params}`);
}
