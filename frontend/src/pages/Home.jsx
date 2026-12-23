import { useAuth } from "../context/AuthContext";
import LandingPage from "./LandingPage";
import StudentHub from "./StudentHub";
import "../styles/home.scss";

export default function Home() {
  const { isAuthenticated } = useAuth();
  return isAuthenticated ? <StudentHub /> : <LandingPage />;
}
