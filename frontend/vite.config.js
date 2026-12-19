import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

import autoDarkColors from "./tools/autoDarkColors.js";

export default defineConfig({
  plugins: [react()],

  // Every stylesheet colour gets a matching dark-theme colour (see tools/autoDarkColors.js).
  css: {
    postcss: {
      plugins: [autoDarkColors()],
    },
  },

  server: {
    port: 5173,
  },

  // The one large chunk is Three.js (~140 kB gzipped), loaded only where the robot appears.
  build: { chunkSizeWarningLimit: 600 },
});
