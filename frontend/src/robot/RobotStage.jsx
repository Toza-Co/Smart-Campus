import { useEffect, useRef } from "react";
import * as THREE from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

import { createRobot } from "./robotModel";
import { TIERS } from "./quality";

/**
 * Draws the robot. Loaded lazily (with Three.js) by RobotCompanion, which
 * moves this canvas around the page and writes what the robot should do into
 * `motionRef.current` (read here every frame).
 */
export default function RobotStage({ tier, motionRef, onReady }) {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const motion = motionRef.current;
    const settings = TIERS[tier] ?? TIERS.medium;

    const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, settings.pixelRatio));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;

    const scene = new THREE.Scene();
    const pmrem = new THREE.PMREMGenerator(renderer);
    const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = environment;

    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 50);
    camera.position.set(0, 0.15, 10.2);
    camera.lookAt(0, -0.2, 0);

    scene.add(new THREE.HemisphereLight("#ffffff", "#9cc3ff", 1.1));
    const key = new THREE.DirectionalLight("#ffffff", 1.6);
    key.position.set(3, 5, 6);
    scene.add(key);
    const rim = new THREE.DirectionalLight("#6fc6ff", 2.2);
    rim.position.set(-4, 2, -5);
    scene.add(rim);

    const robot = createRobot({ sparks: settings.sparks });
    scene.add(robot.group);

    const resize = () => {
      const { clientWidth: width, clientHeight: height } = canvas.parentElement;
      if (!width || !height) return;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(canvas.parentElement);

    const clock = new THREE.Clock();
    const frameTime = 1 / settings.fps;
    let elapsed = 0;
    let time = 0;
    let frame = 0;
    let readyCalled = false;

    const loop = () => {
      frame = requestAnimationFrame(loop);
      const delta = Math.min(clock.getDelta(), 0.1);
      if (!motion.active || document.hidden) return;

      elapsed += delta;
      if (elapsed < frameTime * 0.98) return;
      const dt = Math.min(elapsed, 0.1);
      elapsed = 0;
      time += dt;

      // Spin coasts to a stop after a drag.
      if (!motion.dragging) motion.spinVelocity *= Math.exp(-2.2 * dt);

      // Zoom in a little when docked, so the robot fills its disc.
      const zoom = motion.zoom ?? 1;
      if (Math.abs(camera.zoom - zoom) > 0.001) {
        camera.zoom += (zoom - camera.zoom) * (1 - Math.exp(-6 * dt));
        camera.updateProjectionMatrix();
      }

      robot.update({
        time,
        dt,
        lookX: motion.lookX,
        lookY: motion.lookY,
        vx: motion.vx,
        vy: motion.vy,
        spinVelocity: motion.spinVelocity,
        waving: motion.waving,
        happy: motion.happy,
        dizzy: motion.dizzy,
        showShadow: motion.showShadow,
      });
      renderer.render(scene, camera);

      if (!readyCalled) {
        readyCalled = true;
        onReady?.();
      }
    };
    frame = requestAnimationFrame(loop);

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      robot.dispose();
      environment.dispose();
      pmrem.dispose();
      renderer.dispose();
    };
  }, [tier, motionRef, onReady]);

  return <canvas ref={canvasRef} className="robot-companion__canvas" />;
}
