import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "phase24-live.spec.ts",
  timeout: 120_000,
  workers: 1,
  retries: 0,
  expect: { timeout: 30_000 },
  outputDir: process.env.PHASE24_LIVE_OUTPUT ?? "test-results/phase24-live",
  use: {
    baseURL: process.env.PHASE24_LIVE_WEB_URL ?? "http://127.0.0.1:13024",
    screenshot: "only-on-failure",
  },
});
