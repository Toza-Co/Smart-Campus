import { useSyncExternalStore } from "react";

/**
 * Light / dark theme. The page starts with the device's setting; once the
 * student picks one with the toggle, that choice is remembered. The inline
 * script in index.html applies it before the first paint, so there is no flash.
 */
export const THEME_KEY = "smartcampus.theme";
const THEME_COLOR = { light: "#0B2D62", dark: "#0a1222" };
const CHANGE_EVENT = "smartcampus:theme";

export const getTheme = () =>
  document.documentElement.dataset.theme === "dark" ? "dark" : "light";

function apply(theme) {
  document.documentElement.dataset.theme = theme;
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", THEME_COLOR[theme]);
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

/** Switches theme with a short cross-fade (skipped for reduced motion). */
function switchTo(theme) {
  if (getTheme() === theme) return;
  const root = document.documentElement;

  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    apply(theme);
    return;
  }

  // Chrome, Edge, Safari 18+: the browser cross-fades a snapshot of the page.
  if (document.startViewTransition) {
    document.startViewTransition(() => apply(theme));
    return;
  }

  // Others: fade colours for a moment, then drop the transition again.
  root.classList.add("theme-transition");
  apply(theme);
  window.setTimeout(() => root.classList.remove("theme-transition"), 450);
}

export function setTheme(theme) {
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    /* storage unavailable: the choice lasts for this visit */
  }
  switchTo(theme);
}

// Follow the device setting until the student has picked a theme.
const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
systemDark.addEventListener("change", (event) => {
  let saved = null;
  try {
    saved = localStorage.getItem(THEME_KEY);
  } catch {
    /* ignore */
  }
  if (!saved) switchTo(event.matches ? "dark" : "light");
});

const subscribe = (callback) => {
  window.addEventListener(CHANGE_EVENT, callback);
  return () => window.removeEventListener(CHANGE_EVENT, callback);
};

export const useTheme = () => useSyncExternalStore(subscribe, getTheme);
