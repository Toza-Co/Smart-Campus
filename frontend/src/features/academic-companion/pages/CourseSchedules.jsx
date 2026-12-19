import { CalendarDays } from "lucide-react";

import Card from "../../../components/ui/Card";
import { courses } from "../data/mockCourses";

export default function CourseSchedules() {
  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">COURSE TIMETABLE</p>
          <h1>Course Schedules</h1>
          <p>Explore sample course meeting times and possible clashes.</p>
        </div>
      </div>

      <Card>
        <div className="section-heading">
          <h2>Sample Course Timetable</h2>
          <CalendarDays color="#087BF5" />
        </div>

        <div className="table-wrapper">
          <table className="data-table data-table--stack">
            <thead>
              <tr>
                <th>Course</th>
                <th>Course Name</th>
                <th>Day</th>
                <th>Time</th>
                <th>Credits</th>
              </tr>
            </thead>

            <tbody>
              {courses.map((course) => (
                <tr key={course.id}>
                  <td data-label="Course">{course.id}</td>
                  <td data-label="Course Name">{course.name}</td>
                  <td data-label="Day">{course.day}</td>
                  <td data-label="Time">
                    {course.start} – {course.end}
                  </td>
                  <td data-label="Credits">{course.credits}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <p className="muted small-text">
          These are fictional timetable entries. Actual sections,
          availability, and section-change procedures require
          verified university schedule information.
        </p>
      </Card>
    </div>
  );
}