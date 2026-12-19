import { existsSync } from "node:fs";
import process from "node:process";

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
    // Lets phones and other devices on the network use the API through this
    // dev server (see src/services/api.js). Inside Docker Compose the backend
    // is the `backend` service, not localhost.
    proxy: {
      "/api": {
        target:
          process.env.API_PROXY_TARGET ||
          (existsSync("/.dockerenv") ? "http://backend:8000" : "http://localhost:8000"),
        changeOrigin: true,
      },
    },
  },

  // The one large chunk is Three.js (~140 kB gzipped), loaded only where the robot appears.
  build: { chunkSizeWarningLimit: 600 },
});
