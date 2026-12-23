import path from "path"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// Dev server proxies /api to the OpenKB REST API on :7566; production
// serves the built bundle from the same origin via FastAPI StaticFiles.
// outDir MUST stay ../openkb/web — the wheel packages it from there
// (see pyproject.toml [tool.hatch.build] artifacts).
export default defineConfig({
  base: "/",
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  build: {
    outDir: "../openkb/web",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:7566",
        // Keep the browser's own Host header. The API's Origin guard treats a
        // request as same-origin when Origin matches Host; rewriting Host to
        // the target (changeOrigin enabled) made every state-changing request
        // a 403 unless the dev server ran on exactly localhost:5173.
        changeOrigin: false,
      },
    },
  },
})
