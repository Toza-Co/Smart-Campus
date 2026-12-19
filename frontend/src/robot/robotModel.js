import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";

/**
 * The NU Assistant robot, built from simple shapes (no model or texture
 * files): a rounded white body with a navy graduation cap, glowing eyes, two
 * floating hands and a hover thruster. `update()` animates it each frame from
 * the state the stage passes in (where to look, how fast it is flying, ...).
 */

const COLORS = {
  shell: "#f3f7ff",
  navy: "#0b2d62",
  blue: "#087bf5",
  visor: "#06142e",
  glow: "#5fe0ff",
  gold: "#f4b740",
};

/** A soft round spot, used for glows, sparks and the shadow. */
function radialTexture(inner, outer) {
  const size = 128;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  gradient.addColorStop(0, inner);
  gradient.addColorStop(1, outer);
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, size, size);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

/** A glowing spiral drawn onto a canvas, used for dizzy eyes. */
function spiralTexture(color = COLORS.glow) {
  const size = 128;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  ctx.strokeStyle = color;
  ctx.lineWidth = 10;
  ctx.lineCap = "round";
  ctx.shadowColor = color;
  ctx.shadowBlur = 10;
  ctx.beginPath();
  const cx = size / 2;
  const cy = size / 2;
  const turns = 2.4;
  const steps = 90;
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const angle = t * turns * Math.PI * 2;
    const radius = t * (size * 0.39);
    const x = cx + Math.cos(angle) * radius;
    const y = cy + Math.sin(angle) * radius;
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.stroke();
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

/** A glowing 4-point cartoon star, orbiting the cap when dizzy. */
function starTexture(color = "#ffe066") {
  const size = 128;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  const cx = size / 2;
  const cy = size / 2;
  const outer = size * 0.4;
  const inner = size * 0.16;
  ctx.fillStyle = color;
  ctx.shadowColor = color;
  ctx.shadowBlur = 14;
  ctx.beginPath();
  for (let i = 0; i < 10; i++) {
    const r = i % 2 === 0 ? outer : inner;
    const a = (i * Math.PI) / 5 - Math.PI / 2;
    const x = cx + Math.cos(a) * r;
    const y = cy + Math.sin(a) * r;
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.closePath();
  ctx.fill();
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

const damp = (current, target, lambda, dt) =>
  THREE.MathUtils.lerp(current, target, 1 - Math.exp(-lambda * dt));

export function createRobot({ sparks = 0 } = {}) {
  const disposables = [];
  const keep = (thing) => (disposables.push(thing), thing);

  const shell = keep(
    new THREE.MeshPhysicalMaterial({
      color: COLORS.shell,
      roughness: 0.32,
      clearcoat: 1,
      clearcoatRoughness: 0.18,
    })
  );
  const navy = keep(
    new THREE.MeshPhysicalMaterial({
      color: COLORS.navy,
      roughness: 0.38,
      metalness: 0.15,
      clearcoat: 0.6,
    })
  );
  const blue = keep(
    new THREE.MeshPhysicalMaterial({
      color: COLORS.blue,
      roughness: 0.3,
      metalness: 0.1,
      clearcoat: 0.8,
    })
  );
  const visor = keep(
    new THREE.MeshPhysicalMaterial({
      color: COLORS.visor,
      roughness: 0.12,
      metalness: 0.4,
      clearcoat: 1,
      clearcoatRoughness: 0.05,
    })
  );
  const gold = keep(
    new THREE.MeshStandardMaterial({ color: COLORS.gold, roughness: 0.35, metalness: 0.5 })
  );
  const glow = keep(new THREE.MeshBasicMaterial({ color: COLORS.glow, toneMapped: false }));
  const additive = (color, opacity) =>
    keep(
      new THREE.MeshBasicMaterial({
        color,
        transparent: true,
        opacity,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        toneMapped: false,
      })
    );

  const mesh = (geometry, material) => new THREE.Mesh(keep(geometry), material);

  const root = new THREE.Group(); // floats, tilts while flying
  const spin = new THREE.Group(); // turned by dragging
  root.add(spin);

  /* ---------- body ---------- */
  const body = mesh(new THREE.SphereGeometry(0.82, 48, 32), shell);
  body.scale.set(1, 0.92, 0.9);
  body.position.y = -0.62;
  spin.add(body);

  const band = mesh(new THREE.TorusGeometry(0.8, 0.055, 12, 64), navy);
  band.rotation.x = Math.PI / 2;
  band.position.y = -0.5;
  band.scale.set(1, 0.92, 1);
  spin.add(band);

  const chestRing = mesh(new THREE.TorusGeometry(0.17, 0.035, 12, 40), blue);
  chestRing.position.set(0, -0.76, 0.735);
  chestRing.rotation.x = 0.22;
  spin.add(chestRing);

  const chestLight = mesh(new THREE.CircleGeometry(0.12, 32), glow);
  chestLight.position.set(0, -0.76, 0.742);
  chestLight.rotation.x = 0.22;
  spin.add(chestLight);

  /* ---------- hands (floating, no arms) ---------- */
  const makeHand = (side) => {
    const pivot = new THREE.Group();
    pivot.position.set(side * 0.98, -0.5, 0.05);
    const arm = mesh(new THREE.CapsuleGeometry(0.13, 0.3, 8, 16), shell);
    arm.position.y = -0.22;
    pivot.add(arm);
    const cuff = mesh(new THREE.TorusGeometry(0.13, 0.035, 10, 28), blue);
    cuff.rotation.x = Math.PI / 2;
    cuff.position.y = -0.36;
    pivot.add(cuff);
    pivot.rotation.z = side * 0.35;
    spin.add(pivot);
    return pivot;
  };
  const leftHand = makeHand(-1);
  const rightHand = makeHand(1);

  /* ---------- thruster ---------- */
  const nozzle = mesh(new THREE.CylinderGeometry(0.2, 0.3, 0.22, 32), navy);
  nozzle.position.y = -1.43;
  spin.add(nozzle);

  const flame = mesh(new THREE.ConeGeometry(0.2, 0.7, 24, 1, true), additive("#5fd4ff", 0.75));
  flame.rotation.x = Math.PI;
  flame.position.y = -1.86;
  spin.add(flame);

  const core = mesh(new THREE.ConeGeometry(0.09, 0.38, 16, 1, true), additive("#ffffff", 0.9));
  core.rotation.x = Math.PI;
  core.position.y = -1.7;
  spin.add(core);

  const glowTexture = keep(radialTexture("rgba(120,220,255,1)", "rgba(120,220,255,0)"));
  const thrusterGlow = new THREE.Sprite(
    keep(
      new THREE.SpriteMaterial({
        map: glowTexture,
        transparent: true,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      })
    )
  );
  thrusterGlow.position.y = -1.75;
  thrusterGlow.scale.setScalar(1.3);
  spin.add(thrusterGlow);

  /* ---------- head ---------- */
  const headPivot = new THREE.Group();
  headPivot.position.y = 0.2;
  spin.add(headPivot);

  const neck = mesh(new THREE.CylinderGeometry(0.2, 0.26, 0.22, 24), navy);
  neck.position.y = 0.02;
  headPivot.add(neck);

  const head = mesh(new RoundedBoxGeometry(1.72, 1.26, 1.24, 6, 0.4), shell);
  head.position.y = 0.72;
  headPivot.add(head);

  const face = mesh(new RoundedBoxGeometry(1.4, 0.88, 0.2, 5, 0.1), visor);
  face.position.set(0, 0.7, 0.55);
  headPivot.add(face);

  const eyes = [-0.32, 0.32].map((x) => {
    const eye = mesh(new THREE.CapsuleGeometry(0.1, 0.16, 8, 16), glow);
    eye.position.set(x, 0.76, 0.66);
    headPivot.add(eye);
    return eye;
  });

  // Spiral eyes that replace the normal glowing eyes when spun dizzy.
  const dizzyEyeMat = keep(
    new THREE.MeshBasicMaterial({
      map: keep(spiralTexture()),
      transparent: true,
      opacity: 0,
      depthWrite: false,
      toneMapped: false,
    })
  );
  const dizzyEyes = [-0.32, 0.32].map((x) => {
    const spiral = mesh(new THREE.PlaneGeometry(0.36, 0.36), dizzyEyeMat);
    spiral.position.set(x, 0.76, 0.675);
    spiral.visible = false;
    headPivot.add(spiral);
    return spiral;
  });

  const mouth = mesh(new THREE.TorusGeometry(0.14, 0.028, 8, 28, Math.PI), glow);
  mouth.rotation.z = Math.PI;
  mouth.position.set(0, 0.52, 0.66);
  headPivot.add(mouth);

  // Orbiting cartoon stars above the graduation cap while dizzy.
  const starsHalo = new THREE.Group();
  starsHalo.position.y = 1.72;
  starsHalo.visible = false;
  headPivot.add(starsHalo);
  const starMat = keep(
    new THREE.SpriteMaterial({
      map: keep(starTexture()),
      transparent: true,
      opacity: 0,
      depthWrite: false,
      toneMapped: false,
    })
  );
  const dizzyStars = [0, 1, 2].map((idx) => {
    const star = new THREE.Sprite(starMat);
    const angle = (idx / 3) * Math.PI * 2;
    star.position.set(Math.cos(angle) * 0.92, 0, Math.sin(angle) * 0.92);
    star.scale.setScalar(0.34);
    starsHalo.add(star);
    return { star, angle };
  });

  for (const side of [-1, 1]) {
    const ear = mesh(new THREE.CylinderGeometry(0.2, 0.2, 0.14, 28), blue);
    ear.rotation.z = Math.PI / 2;
    ear.position.set(side * 0.9, 0.72, 0);
    headPivot.add(ear);
    const earLight = mesh(new THREE.CylinderGeometry(0.09, 0.09, 0.16, 20), glow);
    earLight.rotation.z = Math.PI / 2;
    earLight.position.copy(ear.position);
    headPivot.add(earLight);
  }

  /* ---------- graduation cap ---------- */
  const cap = new THREE.Group();
  cap.position.y = 1.36;
  cap.rotation.z = -0.1;
  headPivot.add(cap);

  const capBase = mesh(new THREE.CylinderGeometry(0.48, 0.52, 0.24, 32), navy);
  cap.add(capBase);

  const board = mesh(new THREE.BoxGeometry(1.45, 0.07, 1.45), navy);
  board.position.y = 0.15;
  board.rotation.y = Math.PI / 4;
  cap.add(board);

  const button = mesh(new THREE.SphereGeometry(0.07, 16, 12), gold);
  button.position.y = 0.2;
  cap.add(button);

  const tassel = new THREE.Group();
  tassel.position.y = 0.2;
  cap.add(tassel);
  const cord = mesh(new THREE.CylinderGeometry(0.018, 0.018, 0.72, 8), gold);
  cord.rotation.z = Math.PI / 2;
  cord.position.x = 0.36;
  tassel.add(cord);
  const drop = new THREE.Group();
  drop.position.x = 0.72;
  tassel.add(drop);
  const dropCord = mesh(new THREE.CylinderGeometry(0.018, 0.018, 0.3, 8), gold);
  dropCord.position.y = -0.15;
  drop.add(dropCord);
  const fringe = mesh(new THREE.CylinderGeometry(0.03, 0.07, 0.22, 12), gold);
  fringe.position.y = -0.38;
  drop.add(fringe);

  /* ---------- sparks trailing the thruster ---------- */
  let sparkPoints = null;
  const sparkState = [];
  if (sparks > 0) {
    const positions = new Float32Array(sparks * 3);
    const geometry = keep(new THREE.BufferGeometry());
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    sparkPoints = new THREE.Points(
      geometry,
      keep(
        new THREE.PointsMaterial({
          map: keep(radialTexture("rgba(170,235,255,1)", "rgba(170,235,255,0)")),
          size: 0.16,
          transparent: true,
          blending: THREE.AdditiveBlending,
          depthWrite: false,
        })
      )
    );
    for (let i = 0; i < sparks; i++) sparkState.push({ life: Math.random(), x: 0, y: 0, z: 0, vx: 0, vy: 0 });
    root.add(sparkPoints);
  }

  /* ---------- shadow (hero only) ---------- */
  const shadow = mesh(
    new THREE.PlaneGeometry(2.4, 2.4),
    keep(
      new THREE.MeshBasicMaterial({
        map: keep(radialTexture("rgba(4,20,50,0.45)", "rgba(4,20,50,0)")),
        transparent: true,
        depthWrite: false,
      })
    )
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = -2.5;

  const group = new THREE.Group();
  group.add(root, shadow);

  /* ---------- animation ---------- */
  let nextBlink = 2;
  let blink = 0;

  /**
   * state: { time, dt, lookX, lookY (-1..1), vx, vy (px/s while flying),
   *          spinVelocity, waving (0..1), happy (0..1), dizzy (0..1), showShadow }
   */
  function update(state) {
    const { time, dt } = state;
    const dizzy = state.dizzy ?? 0;

    // Hover: gentle bob and sway, plus a wobbly side-to-side drift when dizzy.
    const bob = Math.sin(time * 1.9) * 0.12 + Math.sin(time * 5.6) * 0.04 * dizzy;
    root.position.y = bob;
    root.position.x = damp(root.position.x, Math.sin(time * 3.4) * 0.18 * dizzy, 6, dt);

    // Lean into the flight direction; wobble when dizzy; settle when still.
    const tiltZ = THREE.MathUtils.clamp(-state.vx * 0.0009, -0.55, 0.55);
    const tiltX = THREE.MathUtils.clamp(state.vy * 0.0006, -0.4, 0.4);
    const dizzySwayZ = Math.sin(time * 4.2) * 0.18 * dizzy;
    const dizzySwayX = Math.cos(time * 3.3) * 0.12 * dizzy;
    root.rotation.z = damp(root.rotation.z, tiltZ + Math.sin(time * 1.3) * 0.04 + dizzySwayZ, 6, dt);
    root.rotation.x = damp(root.rotation.x, tiltX + dizzySwayX, 6, dt);

    // Drag spin with coasting.
    spin.rotation.y += state.spinVelocity * dt;
    if (Math.abs(state.spinVelocity) < 0.05) {
      // Ease back to facing the viewer.
      const nearest = Math.round(spin.rotation.y / (Math.PI * 2)) * Math.PI * 2;
      spin.rotation.y = damp(spin.rotation.y, nearest, 2.5, dt);
    }

    // Head follows the cursor normally, or rolls woozily when dizzy.
    const lookBlend = 1 - dizzy * 0.75;
    headPivot.rotation.y = damp(
      headPivot.rotation.y,
      state.lookX * 0.55 * lookBlend + Math.sin(time * 3.1) * 0.25 * dizzy,
      8,
      dt
    );
    headPivot.rotation.x = damp(
      headPivot.rotation.x,
      state.lookY * 0.3 * lookBlend + Math.cos(time * 4.4) * 0.18 * dizzy,
      8,
      dt
    );
    headPivot.rotation.z = damp(
      headPivot.rotation.z,
      -state.lookX * 0.06 * lookBlend + Math.sin(time * 5.2) * 0.24 * dizzy,
      8,
      dt
    );

    // Blink every few seconds; squint when happy; swap to spinning spirals when dizzy.
    nextBlink -= dt;
    if (nextBlink <= 0) {
      blink = 1;
      nextBlink = 2.5 + Math.random() * 3;
    }
    blink = Math.max(0, blink - dt * 7);
    const open = 1 - Math.sin(blink * Math.PI) * 0.9;
    const squint = 1 - state.happy * 0.55;
    const normalEyeScale = Math.max(0, 1 - dizzy * 1.4);
    for (const eye of eyes) {
      eye.visible = normalEyeScale > 0.02;
      eye.scale.set(normalEyeScale, Math.max(0.12, open * squint) * normalEyeScale, normalEyeScale);
    }

    const showDizzy = dizzy > 0.02;
    dizzyEyeMat.opacity = Math.min(1, dizzy * 1.35);
    dizzyEyes[0].visible = showDizzy;
    dizzyEyes[1].visible = showDizzy;
    if (showDizzy) {
      const s = 0.65 + dizzy * 0.45;
      dizzyEyes[0].scale.setScalar(s);
      dizzyEyes[1].scale.setScalar(s);
      dizzyEyes[0].rotation.z = time * 8.5;
      dizzyEyes[1].rotation.z = -time * 8.5;
    }

    // Orbiting cartoon stars halo around the graduation cap.
    starsHalo.visible = showDizzy;
    if (showDizzy) {
      starMat.opacity = dizzy;
      starsHalo.rotation.y = time * 4.4;
      starsHalo.rotation.z = Math.sin(time * 2.8) * 0.2;
      for (const item of dizzyStars) {
        item.star.position.y = Math.sin(time * 6 + item.angle) * 0.12;
        item.star.scale.setScalar(0.34 * dizzy);
      }
    }

    // Mouth turns into a tiny quivering woozy expression while dizzy.
    mouth.rotation.z = Math.PI + Math.sin(time * 16) * 0.22 * dizzy;
    mouth.scale.set(
      (1 + state.happy * 0.5) * (1 - dizzy * 0.42),
      (1 + state.happy * 0.7) * (1 - dizzy * 0.3),
      1
    );

    // Graduation cap tips slightly askew when dizzy.
    cap.rotation.z = damp(cap.rotation.z, -0.1 + Math.sin(time * 6.2) * 0.14 * dizzy, 8, dt);

    // Hands: idle float, right hand waves, both flail out for balance when dizzy.
    const dizzyBalance = dizzy * 0.75;
    leftHand.rotation.z = damp(
      leftHand.rotation.z,
      -0.35 - dizzyBalance + Math.sin(time * (2.2 + dizzy * 5)) * (0.08 + dizzy * 0.2),
      10,
      dt
    );
    leftHand.rotation.x = Math.sin(time * 1.7) * (0.12 + dizzy * 0.2);
    const wave = state.waving > 0 ? Math.sin(time * 14) * 0.45 * state.waving : 0;
    rightHand.rotation.z = damp(
      rightHand.rotation.z,
      0.35 + state.waving * 2.2 + wave + dizzyBalance + Math.cos(time * 7.2) * 0.2 * dizzy,
      10,
      dt
    );
    rightHand.rotation.x = Math.sin(time * 1.9 + 1) * (0.12 + dizzy * 0.2);

    // Tassel swings with flight, spin centrifugal whip, and dizzy wobble.
    const spinWhip = THREE.MathUtils.clamp(state.spinVelocity * 0.06, -0.9, 0.9);
    drop.rotation.z = damp(
      drop.rotation.z,
      THREE.MathUtils.clamp(state.vx * 0.0012, -0.8, 0.8) + spinWhip + Math.sin(time * 2.4) * (0.1 + dizzy * 0.25),
      5,
      dt
    );
    drop.rotation.x = damp(drop.rotation.x, Math.sin(time * 1.6) * (0.12 + dizzy * 0.22), 5, dt);

    // Thruster flickers, and burns harder while flying.
    const speed = Math.min(1, Math.hypot(state.vx, state.vy) / 1600);
    const flicker = 0.85 + Math.sin(time * 37) * 0.08 + Math.sin(time * 23) * 0.07;
    flame.scale.set(1, (0.8 + speed * 0.9) * flicker, 1);
    core.scale.set(1, (0.8 + speed * 0.6) * flicker, 1);
    thrusterGlow.scale.setScalar((1.1 + speed * 0.8) * flicker);
    chestLight.material.color.setHSL(0.53, 1, 0.62 + Math.sin(time * 2.5) * 0.08);

    // Sparks fall from the nozzle and fade.
    if (sparkPoints) {
      const positions = sparkPoints.geometry.attributes.position.array;
      sparkState.forEach((spark, i) => {
        spark.life += dt * (0.9 + speed);
        if (spark.life >= 1) {
          spark.life = 0;
          spark.x = (Math.random() - 0.5) * 0.25;
          spark.y = -1.9 + bob;
          spark.z = (Math.random() - 0.5) * 0.25;
          spark.vx = (Math.random() - 0.5) * 0.6 + state.vx * 0.0006;
          spark.vy = -1.2 - Math.random() * 1.2;
        }
        spark.x += spark.vx * dt;
        spark.y += spark.vy * dt;
        // Past half-life, park the spark far away instead of fading per point.
        const visible = spark.life < 0.75;
        positions[i * 3] = visible ? spark.x : 999;
        positions[i * 3 + 1] = spark.y - root.position.y;
        positions[i * 3 + 2] = spark.z;
      });
      sparkPoints.geometry.attributes.position.needsUpdate = true;
    }

    shadow.visible = state.showShadow;
    const lift = (bob + 0.12) / 0.24; // 0 low .. 1 high
    shadow.scale.setScalar(1.05 - lift * 0.18);
    shadow.material.opacity = 0.85 - lift * 0.3;
  }

  function dispose() {
    for (const thing of disposables) thing.dispose?.();
  }

  return { group, update, dispose };
}
