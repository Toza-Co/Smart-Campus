import { FileText, FolderOpen, Search } from "lucide-react";
import { useState } from "react";

import Card from "../../../components/ui/Card";

const documents = [
  "Study Plan",
  "Academic Regulations",
  "Internship Application Form",
  "Internship Evaluation Form",
  "Course Registration Guide",
];

export default function DocumentsPage() {
  const [search, setSearch] = useState("");

  const filtered = documents.filter((document) =>
    document.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">STUDENT RESOURCES</p>
          <h1>Documents & Forms</h1>
          <p>Find the university documents needed for academic planning.</p>
        </div>
      </div>

      <div className="search-field regulations-search">
        <Search size={19} />

        <input
          placeholder="Search documents..."
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </div>

      <div className="info-grid">
        {filtered.map((document) => (
          <Card key={document}>
            <FileText size={30} color="#087BF5" />
            <h2>{document}</h2>
            <p>Official document link not yet configured.</p>
            <span className="demo-label">Coming soon</span>
          </Card>
        ))}
      </div>

      {filtered.length === 0 && (
        <Card>
          <FolderOpen />
          <p>No matching documents found.</p>
        </Card>
      )}
    </div>
  );
}