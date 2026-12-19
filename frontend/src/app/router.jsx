import {
  createBrowserRouter,
  Navigate,
} from "react-router-dom";

import AppLayout from "../components/layout/AppLayout";

import Home from "../pages/Home";
import Login from "../pages/Login";
import Register from "../pages/Register";
import Profile from "../pages/Profile";
import NotFound from "../pages/NotFound";
import RequireAuth from "../components/auth/RequireAuth";

import {
  AcademicDashboard,
  AssistantPage,
  CourseGuidance,
  StudyPlan,
  CourseSchedules,
  InternshipGuidance,
  DeadlinesPage,
  Regulations,
  DocumentsPage,
} from "../features/academic-companion";

const router = createBrowserRouter([
  {
    path: "/",
    element: <AppLayout />,
    children: [
      // Signed out: the app starts at the login page.
      {
        index: true,
        element: (
          <RequireAuth>
            <Home />
          </RequireAuth>
        ),
      },
      { path: "login", element: <Login /> },
      { path: "register", element: <Register /> },
      {
        path: "profile",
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
            element: <AcademicDashboard />,
          },
          {
            path: "assistant",
            element: <AssistantPage />,
          },
          {
            path: "courses",
            element: <CourseGuidance />,
          },
          {
            path: "study-plan",
            element: <StudyPlan />,
          },
          {
            path: "schedules",
            element: <CourseSchedules />,
          },
          {
            path: "internships",
            element: <InternshipGuidance />,
          },
          {
            path: "deadlines",
            element: <DeadlinesPage />,
          },
          {
            path: "regulations",
            element: <Regulations />,
          },
          {
            path: "documents",
            element: <DocumentsPage />,
          },
        ],
      },

      {
        path: "assistant",
        element: (
          <Navigate
            to="/academic-companion/assistant"
            replace
          />
        ),
      },

      { path: "*", element: <NotFound /> },
    ],
  },
]);

export default router;