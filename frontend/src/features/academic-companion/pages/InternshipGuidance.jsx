import {
  BriefcaseBusiness,
  FileText,
  ClipboardCheck,
  ExternalLink,
} from "lucide-react";

import Card from "../../../components/ui/Card";

const sections = [
  {
    title: "Internship Eligibility",
    icon: ClipboardCheck,
    description:
      "Review the official eligibility requirements, prerequisite courses, and minimum completed credits.",
  },
  {
    title: "Required Documents",
    icon: FileText,
    description:
      "Find the approved internship forms, company documents, evaluations, and submission instructions.",
  },
  {
    title: "Internship Credit Registration",
    icon: BriefcaseBusiness,
    description:
      "Check which official internship course to register for and how the university awards academic credit.",
  },
];

export default function InternshipGuidance() {
  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">CAREER DEVELOPMENT</p>
          <h1>Internship Guidance</h1>
          <p>
            Understand the steps involved in completing an academic internship.
          </p>
        </div>
      </div>

      <div className="info-grid">
        {sections.map(({ title, icon: Icon, description }) => (
          <Card key={title}>
            <Icon size={30} color="#087BF5" />
            <h2>{title}</h2>
            <p>{description}</p>
            <span className="demo-label">Official details pending</span>
          </Card>
        ))}
      </div>

      <Card>
        <h2>Official Internship Resources</h2>
        <p>
          Links to approved forms, regulations, and internship
          registration information will be added after verification.
        </p>

        <div className="resource-placeholder">
          <ExternalLink size={18} />
          No verified official resource links configured yet.
        </div>
      </Card>
    </div>
  );
}