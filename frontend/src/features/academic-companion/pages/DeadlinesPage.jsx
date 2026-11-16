import { CalendarDays, Clock3 } from "lucide-react";

import Card from "../../../components/ui/Card";
import { deadlines } from "../data/mockDeadlines";

export default function DeadlinesPage() {
  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ACADEMIC CALENDAR</p>
          <h1>Deadlines & Reminders</h1>
          <p>Stay organized with academic planning reminders.</p>
        </div>
      </div>

      <Card>
        <div className="section-heading">
          <h2>Planning Checklist</h2>
          <CalendarDays color="#087BF5" />
        </div>

        <div className="reminder-list">
          {deadlines.map((deadline) => (
            <div className="reminder-row" key={deadline.id}>
              <div className="reminder-icon">
                <Clock3 size={21} />
              </div>

              <div>
                <h3>{deadline.title}</h3>
                <p>{deadline.category}</p>
              </div>

              <span>{deadline.date}</span>
            </div>
          ))}
        </div>

        <p className="muted small-text">
          These are sample planning tasks. Official dates and
          automated notifications have not been connected.
        </p>
      </Card>
    </div>
  );
}