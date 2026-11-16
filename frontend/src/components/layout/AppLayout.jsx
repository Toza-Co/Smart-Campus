import { Outlet } from "react-router-dom";

import Navbar from "./Navbar";
import Sidebar from "./Sidebar";
import Footer from "./Footer";

export default function AppLayout() {
  return (
    <div className="app-shell">
      <Navbar />

      <div className="app-body">
        <Sidebar />

        <div className="main-area">
          <main className="page-content">
            <Outlet />
          </main>

          <Footer />
        </div>
      </div>
    </div>
  );
}