import { CircleUserRound } from "lucide-react";

import Card from "../components/ui/Card";
import { useAuth } from "../context/AuthContext";

export default function Profile() {
  const { studentId, isAuthenticated, logout } = useAuth();

  return (
    <div>
      <div className="page-heading">
        <div>
          <h1>Student Profile</h1>
          <p>Shared profile for all project features.</p>
        </div>
      </div>

      <Card>
        <CircleUserRound size={48} color="#087BF5" />
        <h2>{isAuthenticated ? `Student ${studentId}` : "Demo Student"}</h2>
        <p>
          {isAuthenticated
            ? "Signed in with your student ID."
            : "Profile information will be loaded after login."}
        </p>
        {isAuthenticated && (
          <button type="button" className="btn btn-outline" onClick={logout}>
            Sign out
          </button>
        )}
      </Card>
    </div>
  );
}