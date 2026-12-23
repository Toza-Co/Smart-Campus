import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../context/AuthContext";
import { pickTier } from "./quality";
import "./robot.scss";

// Three.js and the robot load only when a page shows the robot.
const RobotStage = lazy(() => import("./RobotStage"));

const ASSISTANT_PATH = "/academic-companion/assistant";
const STILL_IMAGE = "/images/robot.webp";

/** Where the robot belongs on a page. */
function modeFor(pathname, isAuthenticated) {
  if (pathname === "/") return isAuthenticated ? "dock" : "hero";
  if (pathname.startsWith("/academic-companion") && !pathname.startsWith(ASSISTANT_PATH)) return "dock";
  return "hidden";
}

const dockSize = () => (window.innerWidth < 600 ? 84 : 132);
const dockMargin = () => (window.innerWidth < 600 ? 12 : 24);

/** The home page marks the robot's place with this element (see pages/Home.jsx). */
const heroSlot = () => document.querySelector("[data-robot-slot]");

/**
 * The NU Assistant robot. One robot lives for the whole visit: it hovers in
 * the home page hero, flies down to a corner dock on the Academic Companion
 * pages (click it to open the AI Assistant), and flies away elsewhere.
 * On devices that can't afford 3D, a still picture does the same.
 */
export default function RobotCompanion() {
  const { pathname } = useLocation();
  const { isAuthenticated } = useAuth();
  const navigate = useNavigate();
  const mode = modeFor(pathname, isAuthenticated);

  const [tier] = useState(pickTier);
  const isStatic = tier === "static";
  const [stageReady, setStageReady] = useState(false);
  // Download the 3D robot only once a page actually shows it.
  const [needed, setNeeded] = useState(mode !== "hidden");
  if (mode !== "hidden" && !needed) setNeeded(true);
  const [baseSize, setBaseSize] = useState(300);

  const boxRef = useRef(null);
  const modeRef = useRef(mode);
  const pointer = useRef(null);
  const drag = useRef(null);
  // What the robot should do; the 3D stage reads it every frame.
  const motionRef = useRef({
    active: false,
    lookX: 0,
    lookY: 0,
    vx: 0,
    vy: 0,
    spinVelocity: 0,
    dragging: false,
    waving: 0,
    happy: 0,
    dizzy: 0,
    showShadow: false,
    zoom: 1,
  });
  const effects = useRef({ waveUntil: 0, dizzyUntil: 0, spinEnergy: 0, hover: false });

  useEffect(() => {
    modeRef.current = mode;
    // Lets page styles leave room for the docked robot (see styles/mobile.scss).
    document.documentElement.dataset.robot = mode;
  }, [mode]);

  const onReady = useCallback(() => setStageReady(true), []);

  // Size the drawing to the hero slot, so it stays sharp there.
  useEffect(() => {
    const measure = () => {
      const slot = heroSlot();
      if (slot) setBaseSize(Math.round(Math.min(560, Math.max(220, slot.offsetWidth)) / 20) * 20);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [pathname, isAuthenticated]);

  // Position loop: spring the box toward where the robot belongs.
  useEffect(() => {
    const motion = motionRef.current;
    const box = boxRef.current;
    const snap = isStatic || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const vel = { x: 0, y: 0, size: 0 };
    let last = performance.now();
    let frame = 0;
    let settledHidden = false;

    const targetFor = (currentMode) => {
      if (currentMode === "hero") {
        const slot = heroSlot();
        if (slot) {
          const rect = slot.getBoundingClientRect();
          return { x: rect.left, y: rect.top, size: rect.width };
        }
      }
      const size = dockSize();
      if (currentMode === "dock") {
        const margin = dockMargin();
        return { x: window.innerWidth - size - margin, y: window.innerHeight - size - margin, size };
      }
      return { x: window.innerWidth + 80, y: -size - 120, size }; // off the top-right
    };

    // Fly in from the right; on pages without the robot, start out of sight.
    const pos =
      modeRef.current === "hidden"
        ? { ...targetFor("hidden") }
        : { x: window.innerWidth + 60, y: window.innerHeight * 0.55, size: dockSize() };

    const tick = (now) => {
      frame = requestAnimationFrame(tick);
      const dt = Math.min((now - last) / 1000, 0.05);
      last = now;

      const currentMode = modeRef.current;
      const target = targetFor(currentMode);

      if (snap) {
        Object.assign(pos, target);
        vel.x = vel.y = vel.size = 0;
      } else {
        // Slightly bouncy spring, so the flight overshoots a little and settles.
        const stiffness = 26;
        const damping = 2 * Math.sqrt(stiffness) * 0.78;
        for (const key of ["x", "y", "size"]) {
          vel[key] += ((target[key] - pos[key]) * stiffness - vel[key] * damping) * dt;
          pos[key] += vel[key] * dt;
        }
      }

      const distance = Math.hypot(target.x - pos.x, target.y - pos.y);
      const hidden = currentMode === "hidden" && distance < 30;
      if (hidden !== settledHidden) {
        settledHidden = hidden;
        box.style.visibility = hidden ? "hidden" : "visible";
      }

      const onScreen =
        pos.y < window.innerHeight && pos.y + pos.size > 0 && pos.x < window.innerWidth && pos.x + pos.size > 0;
      motion.active = !hidden && onScreen;
      motion.vx = vel.x;
      motion.vy = vel.y;
      motion.showShadow = currentMode === "hero";
      motion.zoom = currentMode === "dock" ? 1.32 : 1;

      // Look toward the cursor.
      const centerX = pos.x + pos.size / 2;
      const centerY = pos.y + pos.size * 0.4;
      if (pointer.current) {
        const reach = Math.max(260, pos.size * 1.6);
        motion.lookX = Math.max(-1, Math.min(1, (pointer.current.x - centerX) / reach));
        motion.lookY = Math.max(-1, Math.min(1, (pointer.current.y - centerY) / reach));
      }

      // Wave, smile, and fast-spin dizziness ease in and out.
      const fastSpin = Math.abs(motion.spinVelocity);
      if (fastSpin > 7) {
        effects.current.spinEnergy += (fastSpin - 7) * dt;
        if (effects.current.spinEnergy >= 3.0) {
          const wasDizzy = now < effects.current.dizzyUntil;
          effects.current.dizzyUntil = now + 4000;
          effects.current.spinEnergy = 0;
          if (!wasDizzy) window.dispatchEvent(new Event("robot:dizzy"));
        }
      } else {
        effects.current.spinEnergy = Math.max(0, effects.current.spinEnergy - dt * 2.4);
      }

      const dizzy = now < effects.current.dizzyUntil ? 1 : 0;
      motion.dizzy += (dizzy - motion.dizzy) * Math.min(1, dt * 6);
      const waving = !dizzy && now < effects.current.waveUntil ? 1 : 0;
      motion.waving += (waving - motion.waving) * Math.min(1, dt * 8);
      const happy = !dizzy && (effects.current.hover || waving) ? 1 : 0;
      motion.happy += (happy - motion.happy) * Math.min(1, dt * 8);

      const scale = pos.size / box.offsetWidth;
      box.style.transform = `translate3d(${pos.x}px, ${pos.y}px, 0) scale(${scale})`;
    };
    frame = requestAnimationFrame(tick);

    const onPointerMove = (event) => {
      pointer.current = { x: event.clientX, y: event.clientY };
    };
    window.addEventListener("pointermove", onPointerMove, { passive: true });

    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointermove", onPointerMove);
    };
  }, [isStatic]);

  /* ---------- interaction ---------- */

  const onPointerDown = (event) => {
    if (modeRef.current !== "hero" || event.button !== 0) return;
    drag.current = { x: event.clientX, lastX: event.clientX, lastTime: performance.now(), moved: false };
    motionRef.current.dragging = true;
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onPointerMoveBox = (event) => {
    const current = drag.current;
    if (!current) return;
    const now = performance.now();
    const dx = event.clientX - current.lastX;
    const dt = Math.max(0.008, (now - current.lastTime) / 1000);
    if (Math.abs(event.clientX - current.x) > 6) current.moved = true;
    // Drag across the robot's width for about half a turn (capped for smooth spin).
    motionRef.current.spinVelocity = Math.max(-36, Math.min(36, (dx / dt) * 0.012));
    current.lastX = event.clientX;
    current.lastTime = now;
  };

  const endDrag = () => {
    motionRef.current.dragging = false;
    // Leave `drag.current` for the click handler to see if this was a drag.
    setTimeout(() => (drag.current = null));
  };

  const onClick = () => {
    if (drag.current?.moved) return;
    if (modeRef.current === "dock" && isAuthenticated) {
      navigate(ASSISTANT_PATH);
      return;
    }
    effects.current.waveUntil = performance.now() + 1600;
    window.dispatchEvent(new Event("robot:poke"));
  };

  const docked = mode === "dock";

  return (
    <button
      ref={boxRef}
      type="button"
      className={`robot-companion is-${mode}${isStatic ? " is-static" : ""}`}
      style={{ width: baseSize, height: baseSize }}
      aria-label={docked ? "Open NU Assistant" : undefined}
      aria-hidden={docked ? undefined : true}
      tabIndex={docked ? 0 : -1}
      data-tooltip="Ask NU Assistant"
      onClick={onClick}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMoveBox}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onPointerEnter={() => (effects.current.hover = true)}
      onPointerLeave={() => (effects.current.hover = false)}
    >
      {(isStatic || !stageReady) && (
        <img className="robot-companion__still" src={STILL_IMAGE} alt="" draggable={false} />
      )}
      {!isStatic && needed && (
        <Suspense fallback={null}>
          <RobotStage tier={tier} motionRef={motionRef} onReady={onReady} />
        </Suspense>
      )}
    </button>
  );
}
