import { CircleUserRound } from "lucide-react";

import Card from "../components/ui/Card";

export default function Profile() {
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
        <h2>Demo Student</h2>
        <p>Profile information will be loaded after login.</p>
      </Card>
    </div>
  );
}