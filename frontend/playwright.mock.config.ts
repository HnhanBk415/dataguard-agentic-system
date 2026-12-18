import { defineConfig } from "@playwright/test";

/** Screen tests against the Figma scenario. They run on the labelled MOCK API, so no backend is needed. */
const url = "http://127.0.0.1:5174";

export default defineConfig({
  testDir: "./tests/mock",
  fullyParallel: true,
  use: { baseURL: url, channel: "chrome", timezoneId: "Asia/Ho_Chi_Minh", viewport: { width: 1440, height: 1024 } },
  webServer: { command: "npx vite --host 127.0.0.1 --port 5174 --strictPort", url, env: { VITE_ENABLE_MOCKS: "true" } },
});
