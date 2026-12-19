import { useEffect } from "react";
import { Outlet, useMatches, useNavigation } from "react-router-dom";

import Navbar from "./Navbar";
import Footer from "./Footer";
import RobotCompanion from "../../robot/RobotCompanion";

const SITE_NAME = "Smart Campus";

export default function AppLayout() {
  const matches = useMatches();
  const navigation = useNavigation();
  const pageLoading = navigation.state === "loading";

  // Each route names its page in `handle.title` (see app/router.jsx).
  const title = [...matches].reverse().find((match) => match.handle?.title)
    ?.handle.title;

  useEffect(() => {
    document.title = title ? `${title} · ${SITE_NAME}` : SITE_NAME;
  }, [title]);

  return (
    <div className="app-shell top-nav-layout">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>

      <Navbar />

      {pageLoading && (
        <div className="route-progress" role="progressbar" aria-label="Loading page" />
      )}

      <main
        id="main-content"
        className="main-content"
        tabIndex={-1}
        aria-busy={pageLoading || undefined}
      >
        <Outlet />
      </main>

      <Footer />

      <RobotCompanion />
    </div>
  );
}
