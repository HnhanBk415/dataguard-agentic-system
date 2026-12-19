import { defineConfig } from "@playwright/test";

const preview = "http://127.0.0.1:4173";
const api = "http://127.0.0.1:8000";

export default defineConfig({
  testDir: "./tests",
  testIgnore: "mock/**",
  use: { baseURL: preview, channel: "chrome", timezoneId: "Asia/Ho_Chi_Minh" },
  webServer: [
    {
      command: "python -m dataguard.cli seed && python -m uvicorn dataguard.api.app:app --host 127.0.0.1 --port 8000",
      cwd: "..",
      url: `${api}/openapi.json`,
      env: { PYTHONPATH: "backend/src", DATAGUARD_CONFIG_DIR: "backend/configs", DATAGUARD_DB_PATH: "frontend/test-results/session.sqlite", DATAGUARD_LLM_PROVIDER: "fixed" },
    },
    {
      command: "npm run build && npm run preview -- --strictPort",
      url: preview,
      env: { VITE_API_BASE_URL: api },
    },
  ],
});
