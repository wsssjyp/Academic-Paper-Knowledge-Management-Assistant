import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "context-management.spec.ts",
  timeout: 30_000,
  workers: 1,
  use: { baseURL: "http://127.0.0.1:3013", trace: "retain-on-failure" },
  webServer: { command: "npx next dev -H 127.0.0.1 -p 3013", url: "http://127.0.0.1:3013", reuseExistingServer: true, timeout: 120_000 },
  projects: [{ name: "context", use: { ...devices["Desktop Chrome"], channel: process.env.CONTEXT_BROWSER_CHANNEL ?? "msedge" } }],
});
