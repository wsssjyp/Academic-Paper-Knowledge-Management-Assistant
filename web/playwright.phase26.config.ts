import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

// Reuse an installed browser for the existing profile regressions as well as
// the new memory tests; no browser download or app deployment is required.
export default defineConfig({
  ...base,
  projects: base.projects?.map(project => ({
    ...project,
    use: { ...project.use, channel: process.env.PHASE26_BROWSER_CHANNEL ?? "msedge" },
  })),
});
