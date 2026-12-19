/**
 * Picks how much 3D the device can afford. No Three.js import here, so the
 * "static" tier never downloads it.
 *
 *   high    desktop, 1200px and up      pixel ratio <= 1.75, 60 fps
 *   medium  tablets, small laptops      pixel ratio <= 1.35, 60 fps, fewer sparks
 *   low     phones                      pixel ratio <= 1.25, 30 fps, no sparks
 *   static  reduced motion, data saver, no WebGL2, 2 cores or 2 GB or less
 *           -> still picture of the robot (public/images/robot.webp)
 *
 * Force a tier while testing: add ?robot=high (or medium, low, static) to the URL.
 */

export const TIERS = {
  high: { pixelRatio: 1.75, fps: 60, sparks: 46 },
  medium: { pixelRatio: 1.35, fps: 60, sparks: 24 },
  low: { pixelRatio: 1.25, fps: 30, sparks: 0 },
};

function hasWebGL2() {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2", { failIfMajorPerformanceCaveat: true });
    gl?.getExtension("WEBGL_lose_context")?.loseContext();
    return Boolean(gl);
  } catch {
    return false;
  }
}

export function pickTier() {
  const forced = new URLSearchParams(window.location.search).get("robot");
  if (forced === "static" || TIERS[forced]) return forced;

  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const saveData = navigator.connection?.saveData === true;
  const cores = navigator.hardwareConcurrency || 4;
  const memory = navigator.deviceMemory || 4;
  if (reduceMotion || saveData || cores <= 2 || memory <= 2 || !hasWebGL2()) return "static";

  const width = window.innerWidth;
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  if (width < 768 || (coarse && width < 1024)) return "low";
  if (width < 1200 || cores <= 4) return "medium";
  return "high";
}
