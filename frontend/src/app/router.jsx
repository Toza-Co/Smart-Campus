import { createBrowserRouter, Navigate } from "react-router-dom";

import AppLayout from "../components/layout/AppLayout";
import RouteError from "../components/layout/RouteError";
import LoadingSpinner from "../components/ui/LoadingSpinner";
import RequireAuth from "../components/auth/RequireAuth";

import Home from "../pages/Home";
import Login from "../pages/Login";
import Register from "../pages/Register";
import Profile from "../pages/Profile";
import NotFound from "../pages/NotFound";

/**
 * Academic Companion pages are downloaded only when opened, so charts and
 * animation libraries are not part of the first page load.
 */
const page = (load) => async () => ({ Component: (await load()).default });

const router = createBrowserRouter([
  {
    path: "/",
    element: <AppLayout />,
    // Last resort if the layout itself fails.
    errorElement: <RouteError />,
    HydrateFallback: LoadingSpinner,
    children: [
      {
        // Page errors render inside the layout, so the navigation stays usable.
        errorElement: <RouteError />,
        children: [
          // Signed out: the app starts at the login page.
          {
            index: true,
            handle: { title: "Home" },
            element: (
              <RequireAuth>
                <Home />
              </RequireAuth>
            ),
          },
          { path: "login", handle: { title: "Login" }, element: <Login /> },
          {
            path: "register",
            handle: { title: "Register" },
            element: <Register />,
          },
          {
            path: "profile",
            handle: { title: "Profile" },
            element: (
              <RequireAuth>
                <Profile />
              </RequireAuth>
            ),
          },

          {
            path: "academic-companion",
            element: <RequireAuth />,
            children: [
              {
                index: true,
                handle: { title: "Academic Dashboard" },
                lazy: page(() => import("../features/academic-companion/pages/AcademicDashboard")),
              },
              {
                path: "assistant",
                handle: { title: "Ask NU Assistant" },
                lazy: page(() => import("../features/academic-companion/pages/AssistantPage")),
              },
              {
                path: "courses",
                handle: { title: "Course Guidance" },
                lazy: page(() => import("../features/academic-companion/pages/CourseGuidance")),
              },
              {
                path: "study-plan",
                handle: { title: "Study Plan" },
                lazy: page(() => import("../features/academic-companion/pages/StudyPlan")),
              },
              {
                path: "schedules",
                handle: { title: "Course Schedules" },
                lazy: page(() => import("../features/academic-companion/pages/CourseSchedules")),
              },
              {
                path: "internships",
                handle: { title: "Internships" },
                lazy: page(() => import("../features/academic-companion/pages/InternshipGuidance")),
              },
              {
                path: "deadlines",
                handle: { title: "Deadlines" },
                lazy: page(() => import("../features/academic-companion/pages/DeadlinesPage")),
              },
              {
                path: "regulations",
                handle: { title: "Regulations" },
                lazy: page(() => import("../features/academic-companion/pages/Regulations")),
              },
              {
                path: "documents",
                handle: { title: "Documents" },
                lazy: page(() => import("../features/academic-companion/pages/DocumentsPage")),
              },
            ],
          },

          {
            path: "assistant",
            element: <Navigate to="/academic-companion/assistant" replace />,
          },

          { path: "*", handle: { title: "Page not found" }, element: <NotFound /> },
        ],
      },
    ],
  },
]);

export default router;
