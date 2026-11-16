import { useState } from "react";
import { UploadCloud, GraduationCap } from "lucide-react";

import Card from "../../../components/ui/Card";
import { student } from "../data/mockCourses";

export default function StudyPlan() {
  const [fileName, setFileName] = useState("");

  const progress =
    (student.completedCredits / student.requiredCredits) * 100;

  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ACADEMIC RECORDS</p>
          <h1>Study Plan & Transcript</h1>
          <p>Explore your academic progress and degree requirements.</p>
        </div>
      </div>

      <div className="info-grid">
        <Card>
          <GraduationCap size={30} color="#087BF5" />

          <h2>Degree Progress</h2>

          <p>{student.program} — sample study plan</p>

          <h3>
            {student.completedCredits} / {student.requiredCredits} Credits
          </h3>

          <div className="progress-track">
            <div style={{ width: `${progress}%` }} />
          </div>

          <p>{Math.round(progress)}% complete</p>
        </Card>

        <Card>
          <UploadCloud size={30} color="#087BF5" />

          <h2>Transcript Upload</h2>

          <p>
            Choose a transcript file to preview the future upload
            workflow. Files are not uploaded or processed yet.
          </p>

          <label className="file-upload">
            <UploadCloud size={20} />
            Choose Transcript

            <input
              type="file"
              accept=".pdf,.csv,.xlsx"
              onChange={(event) =>
                setFileName(event.target.files?.[0]?.name || "")
              }
            />
          </label>

          {fileName && (
            <p className="upload-filename">
              Selected: {fileName}
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}