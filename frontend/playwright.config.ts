import { defineConfig } from "@playwright/test";

// UI e2e skeleton: boots the packaged REST app (openkb wheel install,
// factory entry point) and runs DOM-level smoke against the Studio shell.
// No LLM calls, no fixture KB required.
// Another port lets two runs work on one machine.
const port = process.env.E2E_PORT ?? "8123";
const url = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  use: { baseURL: url },
  webServer: {
    command: `python3 -m uvicorn openkb.api:create_app --factory --port ${port}`,
    url: `${url}/`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
