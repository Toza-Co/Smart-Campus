import { BookOpenCheck, Scale, Search } from "lucide-react";
import { useState } from "react";

import Card from "../../../components/ui/Card";

const topics = [
  "Course Registration",
  "Prerequisites",
  "Add / Drop",
  "Credit Limits",
  "Academic Standing",
  "Internship Regulations",
];

export default function Regulations() {
  const [search, setSearch] = useState("");

  const filtered = topics.filter((topic) =>
    topic.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="academic-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">ACADEMIC KNOWLEDGE</p>
          <h1>Academic Regulations</h1>
          <p>Browse topics that will link to verified academic policies.</p>
        </div>
      </div>

      <div className="search-field regulations-search">
        <Search size={19} />

        <input
          placeholder="Search regulations..."
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </div>

      <div className="info-grid">
        {filtered.map((topic) => (
          <Card key={topic}>
            <Scale size={28} color="#087BF5" />
            <h2>{topic}</h2>
            <p>Official regulation content will be added here.</p>
            <span className="demo-label">Pending verification</span>
          </Card>
        ))}
      </div>

      {filtered.length === 0 && (
        <Card>
          <BookOpenCheck />
          <p>No matching regulation topics found.</p>
        </Card>
      )}
    </div>
  );
}