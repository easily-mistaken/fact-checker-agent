import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** The API that `factcheck serve` runs; the dev server proxies to it so there is no CORS (spec 0013, AC-17). */
const API = "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Only dist/index.html and dist/assets are served (AC-14), so nothing is copied to the dist root.
  publicDir: false,
  server: {
    proxy: {
      "/articles": API,
      "/health": API,
    },
  },
  build: {
    // Hashed files land in dist/assets, which `factcheck serve` caches for a year (AC-14).
    assetsDir: "assets",
    sourcemap: false,
  },
});
