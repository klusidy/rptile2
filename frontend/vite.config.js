import { fileURLToPath, URL } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { quasar, transformAssetUrls } from "@quasar/vite-plugin";

// Board service base URL for local dev only - the board service always
// serves the built SPA from its own origin in production (main.py's
// StaticFiles mount), so the app itself only ever calls relative /api/...
// paths (see src/api.js); this proxy is what makes that same relative
// path also work against `vite dev`'s own dev server, forwarding to a
// locally-run `uvicorn main:app --reload` (hardware calls correctly 503
// off-board - see board-service/README.md - so this is a real, useful
// local dev loop even without the board reachable).
const BOARD_SERVICE_DEV_TARGET = process.env.BOARD_SERVICE_URL || "http://localhost:8000";   // BOARD_SERVICE_URL=http://192.168.1.101:8000 to develop against the real board

export default defineConfig({
  plugins: [
    vue({ template: { transformAssetUrls } }),
    quasar({ sassVariables: fileURLToPath(new URL("./src/css/quasar-variables.scss", import.meta.url)) }),
  ],
  server: {
    proxy: {
      // ws: true - without it, vite's proxy only forwards plain HTTP
      // requests; a WebSocket upgrade (scope.py's /api/scope/preview)
      // would fail to connect in local dev even though the same path
      // works fine in production (served same-origin, no proxy involved).
      "/api": { target: BOARD_SERVICE_DEV_TARGET, changeOrigin: true, ws: true },
    },
  },
  build: {
    outDir: "dist",
  },
});
