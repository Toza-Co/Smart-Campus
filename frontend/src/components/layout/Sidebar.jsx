import { NavLink, useLocation } from "react-router-dom";

import {
  House,
  Bot,
  BookOpen,
  GraduationCap,
  CalendarDays,
  BriefcaseBusiness,
  Clock,
  Scale,
  FolderOpen,
  UserRound,
  ArrowLeft,
} from "lucide-react";

const base = "/academic-companion";

const academicLinks = [
  { label: "Dashboard", path: base, icon: House },
  { label: "Ask NU Assistant", path: `${base}/assistant`, icon: Bot },
  { label: "Course Guidance", path: `${base}/courses`, icon: BookOpen },
  { label: "Study Plan", path: `${base}/study-plan`, icon: GraduationCap },
  { label: "Course Schedules", path: `${base}/schedules`, icon: CalendarDays },
  { label: "Internships", path: `${base}/internships`, icon: BriefcaseBusiness },
  { label: "Deadlines", path: `${base}/deadlines`, icon: Clock },
  { label: "Regulations", path: `${base}/regulations`, icon: Scale },
  { label: "Documents", path: `${base}/documents`, icon: FolderOpen },
];

const mainLinks = [
  { label: "Home", path: "/", icon: House },
  { label: "Academic Companion", path: base, icon: Bot },
  { label: "Profile", path: "/profile", icon: UserRound },
];

export default function Sidebar() {
  const location = useLocation();

  const isAcademic = location.pathname.startsWith(base);
  const links = isAcademic ? academicLinks : mainLinks;

  return (
    <aside className="sidebar">
      <div className="sidebar-heading">
        {isAcademic ? "ACADEMIC COMPANION" : "MAIN MENU"}
      </div>

      <nav className="sidebar-nav">
        {links.map(({ label, path, icon: Icon }) => (
          <NavLink
            key={path}
            to={path}
            end
            className={({ isActive }) =>
              `sidebar-link ${isActive ? "active" : ""}`
            }
          >
            <Icon size={19} />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>

      {isAcademic && (
        <NavLink to="/" className="sidebar-back">
          <ArrowLeft size={18} />
          Back to Main Website
        </NavLink>
      )}
    </aside>
  );
}