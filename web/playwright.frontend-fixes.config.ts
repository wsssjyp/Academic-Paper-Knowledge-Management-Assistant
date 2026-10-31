import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  workers: 2,
  outputDir: "test-results/frontend-fixes",
  use: { baseURL: process.env.UI_TEST_BASE_URL ?? "http://127.0.0.1:3002", channel: "msedge", viewport: { width: 1440, height: 900 }, trace: "retain-on-failure" },
});
