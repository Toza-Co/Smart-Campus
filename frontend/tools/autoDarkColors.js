/**
 * Automatic dark mode for the app's stylesheets.
 *
 * The styles are written for the light theme. At build time this PostCSS
 * plugin rewrites every colour into `light-dark(<light>, <dark>)`, so the
 * browser picks the right one from `color-scheme` (set by `data-theme` on
 * <html>, see src/styles/theme.scss). The dark colour is derived from the
 * light one and from what the colour is used for:
 *
 *   - backgrounds and borders: light surfaces and tints become dark surfaces
 *     with the same hue; brand colours and dark gradients stay as they are;
 *   - text and icons: dark text becomes light text; light text (on a coloured
 *     button or a dark hero) stays;
 *   - SVG fill/stroke: light tracks and grid lines act as surfaces, dark
 *     shapes and labels as text;
 *   - shadows: become deeper; white highlights are toned down.
 *
 * To keep one declaration exactly as written in both themes, put a
 * `/* theme: keep *\/` comment right after its semicolon. For hand-tuned dark values, write a
 * normal override under `:root[data-theme="dark"]` (see theme.scss).
 */

const NAMED = { white: [255, 255, 255], black: [0, 0, 0] };

const GRAPHIC_PROPS = /^(fill|stroke)$/;
const TEXT_PROPS = /^(color|caret-color|text-decoration-color|-webkit-text-fill-color|column-rule-color)$/;
const SHADOW_PROPS = /^(box-shadow|text-shadow|filter|-webkit-box-shadow)$/;
const SURFACE_PROPS = /^(background|background-color|background-image|border|border-[a-z-]*|outline|outline-color|accent-color|scrollbar-color)$/;
const TEXT_VAR = /(text|muted|navy|ink|fg|heading|title|label)/;
const SURFACE_VAR = /(border|bg|background|surface|line|track|card|panel|soft|tint)/;

/* ---------- colour maths (sRGB <-> OKLCH) ---------- */

const toLinear = (c) => {
  c /= 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
};
const fromLinear = (c) => {
  const v = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
  return Math.round(Math.min(1, Math.max(0, v)) * 255);
};

function rgbToOklch([r, g, b]) {
  const [lr, lg, lb] = [r, g, b].map(toLinear);
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  return [L, Math.hypot(A, B), Math.atan2(B, A)];
}

function oklchToRgb([L, C, h]) {
  const A = C * Math.cos(h);
  const B = C * Math.sin(h);
  const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3;
  const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3;
  const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map(fromLinear);
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Hue of the brand navy ($navy, #0b2d62) in OKLCH, in radians.
const NAVY_HUE = rgbToOklch([11, 45, 98])[2];

/** The dark-theme colour for a light-theme colour, or null to keep it. */
function darkFor(rgb, alpha, role) {
  const [L, C, h] = rgbToOklch(rgb);

  if (role === "surface") {
    // Light surfaces, tints and borders -> dark surfaces of the same hue.
    if (L >= 0.8) {
      const L2 = 0.215 + (1 - L) * 1.35;
      // Pure greys and white get the brand's navy hue, so cards match the page.
      const [C2, h2] = C < 0.012 ? [0.024, NAVY_HUE] : [Math.min(C * 1.1, 0.07), h];
      return { rgb: oklchToRgb([L2, C2, h2]), alpha };
    }
    return null; // brand colours and dark gradients already work on dark
  }

  if (role === "text") {
    // Dark text -> light text. Light text sits on colour already: keep it.
    if (L <= 0.66) {
      const L2 = clamp(1.07 - 0.62 * L, 0.68, 0.95);
      const C2 = L < 0.45 ? C * 0.45 : C;
      return { rgb: oklchToRgb([L2, C2, h]), alpha };
    }
    return null;
  }

  if (role === "graphic") {
    // SVG shapes: light ones are tracks and grid lines, dark ones are labels.
    return darkFor(rgb, alpha, L >= 0.8 ? "surface" : "text");
  }

  if (role === "shadow") {
    if (L < 0.5) return { rgb: [0, 0, 0], alpha: Math.min(0.65, alpha * 1.8) };
    if (L > 0.9 && C < 0.03) return { rgb, alpha: alpha * 0.12 }; // white highlights
    return null; // coloured glows
  }

  return null;
}

/* ---------- value rewriting ---------- */

const COLOR_TOKEN =
  /#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b|rgba?\([^()]*\)|\b(?:white|black)\b/gi;

function parseColor(token) {
  const lower = token.toLowerCase();
  if (NAMED[lower]) return { rgb: NAMED[lower], alpha: 1 };
  if (lower.startsWith("#")) {
    let hex = lower.slice(1);
    if (hex.length <= 4) hex = [...hex].map((c) => c + c).join("");
    const n = (i) => parseInt(hex.slice(i, i + 2), 16);
    return { rgb: [n(0), n(2), n(4)], alpha: hex.length === 8 ? n(6) / 255 : 1 };
  }
  const parts = lower
    .replace(/rgba?\(|\)/g, "")
    .split(/[\s,/]+/)
    .filter(Boolean);
  if (parts.length < 3 || parts.slice(0, 3).some((p) => p.includes("%") || isNaN(+p))) return null;
  const alpha = parts[3] === undefined ? 1 : parts[3].endsWith("%") ? parseFloat(parts[3]) / 100 : +parts[3];
  return { rgb: parts.slice(0, 3).map(Number), alpha };
}

const format = ({ rgb: [r, g, b], alpha }) =>
  alpha >= 0.999 ? `rgb(${r} ${g} ${b})` : `rgb(${r} ${g} ${b} / ${+alpha.toFixed(3)})`;

/** Rewrites the colours in one declaration value, leaving url(...) alone. */
function rewriteValue(value, role) {
  if (value.includes("light-dark(")) return value;
  return value
    .split(/(url\([^)]*\))/i)
    .map((chunk, index) =>
      index % 2 === 1
        ? chunk
        : chunk.replace(COLOR_TOKEN, (token) => {
            const color = parseColor(token);
            if (!color) return token;
            const dark = darkFor(color.rgb, color.alpha, role);
            return dark ? `light-dark(${token}, ${format(dark)})` : token;
          })
    )
    .join("");
}

function roleFor(prop) {
  if (prop.startsWith("--")) {
    if (TEXT_VAR.test(prop)) return "text";
    if (SURFACE_VAR.test(prop)) return "surface";
    return null;
  }
  if (GRAPHIC_PROPS.test(prop)) return "graphic";
  if (TEXT_PROPS.test(prop)) return "text";
  if (SHADOW_PROPS.test(prop)) return "shadow";
  if (SURFACE_PROPS.test(prop)) return "surface";
  return null;
}

function inDarkOverride(decl) {
  for (let node = decl.parent; node; node = node.parent) {
    if (node.selector?.includes('data-theme="dark"') || node.selector?.includes("data-theme=dark")) return true;
  }
  return false;
}

export default function autoDarkColors() {
  return {
    postcssPlugin: "auto-dark-colors",
    Declaration(decl) {
      const next = decl.next();
      if (next?.type === "comment" && /theme:\s*keep/.test(next.text)) return;
      if (inDarkOverride(decl)) return;
      if (decl.parent?.type === "atrule" && decl.parent.name === "font-face") return;
      const role = roleFor(decl.prop.toLowerCase());
      if (!role) return;
      const rewritten = rewriteValue(decl.value, role);
      if (rewritten !== decl.value) decl.value = rewritten;
    },
  };
}
autoDarkColors.postcss = true;
