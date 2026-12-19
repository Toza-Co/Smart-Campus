import { Moon, Sun } from "lucide-react";

import { setTheme, useTheme } from "./theme";

/** Sun / moon switch for the colour theme. */
export default function ThemeToggle({ className = "" }) {
  const theme = useTheme();
  const isDark = theme === "dark";

  return (
    <button
      type="button"
      role="switch"
      aria-checked={isDark}
      aria-label="Dark mode"
      title={isDark ? "Switch to light mode" : "Switch to dark mode"}
      className={`theme-toggle ${isDark ? "is-dark" : "is-light"} ${className}`}
      onClick={() => setTheme(isDark ? "light" : "dark")}
    >
      <span className="theme-toggle__thumb" aria-hidden="true">
        <Sun className="theme-toggle__icon theme-toggle__icon--sun" size={15} />
        <Moon className="theme-toggle__icon theme-toggle__icon--moon" size={15} />
      </span>
    </button>
  );
}
