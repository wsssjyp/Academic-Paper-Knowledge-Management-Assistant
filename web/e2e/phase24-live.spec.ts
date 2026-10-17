import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";

// Explicit opt-in: these tests use the real API and allocate real sandboxes.
test.skip(process.env.PHASE24_LIVE_ACCEPTANCE !== "1", "Dedicated isolated live deployment required");
test.use({ baseURL: process.env.PHASE24_LIVE_WEB_URL ?? "http://127.0.0.1:13024", channel: "msedge" });

test("real user shared files and published project instructions survive page refresh", async ({ page }) => {
  test.setTimeout(120_000);
  const began = Date.now();
  page.on("response", response => {
    if (response.url().includes("/api/v2/")) console.log("LIVE", Date.now() - began, response.status(), new URL(response.url()).pathname);
  });
  const id = randomUUID().replaceAll("-", "");
  const response = await page.request.post("/api/v2/auth/register", {
    data: { username: `phase24-acceptance-ui-${id.slice(0, 12)}`, password: randomUUID(), display_name: "Phase24 acceptance" },
  });
  expect(response.status()).toBe(201);
  const projectResponse = await page.request.post("/api/v2/workspaces", { data: { name: `phase24-acceptance-ui-${id}` } });
  expect(projectResponse.status()).toBe(201);
  const project = await projectResponse.json();
  await page.goto(`/draft?project_id=${project.id}`);
  await page.getByText("共享工作区 ·", { exact: false }).click();
  const panel = page.locator("details").filter({ has: page.locator("summary").filter({ hasText: "共享工作区 ·" }) });
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await expect(page.getByLabel("上传共享文件")).toBeVisible();
  const name = `phase24-acceptance-${id}.txt`;
  await page.getByLabel("上传共享文件").setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from("real browser persistent shared file") });
  await expect(page.getByRole("link", { name, exact: true })).toBeVisible();
  const instruction = `# Acceptance ${id}\nPreserve project isolation.`;
  await page.getByLabel("项目指令", { exact: true }).fill(instruction);
  const publish = page.getByRole("button", { name: "确认发布", exact: true });
  await expect(publish).toBeDisabled();
  await panel.getByRole("button", { name: "预览", exact: true }).click();
  await expect(page.getByRole("heading", { name: `Acceptance ${id}` })).toBeVisible();
  await panel.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect(publish).toBeEnabled();
  page.once("dialog", dialog => dialog.dismiss());
  await publish.click();
  await expect(page.getByText("已发布版本：尚未发布", { exact: true })).toBeVisible();
  page.once("dialog", dialog => dialog.accept());
  await publish.click();
  await expect(page.getByText("已发布版本：尚未发布", { exact: true })).toHaveCount(0);
  const before = await page.request.get(`/api/v2/sandbox/projects/${project.id}/instructions`);
  const published = (await before.json()).published;
  expect(published.version).toMatch(/^[a-f0-9]{64}$/);
  await page.reload();
  await page.getByText("共享工作区 ·", { exact: false }).click();
  await expect(page.getByLabel("项目指令", { exact: true })).toHaveValue(instruction);
  await expect(page.getByText(`已发布版本：${published.version}`, { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name, exact: true })).toBeVisible();
  await page.screenshot({ path: process.env.PHASE24_LIVE_SCREENSHOT ?? "test-results/phase24-live.png", fullPage: true });
  page.once("dialog", dialog => dialog.accept());
  await panel.getByRole("button", { name: "删除", exact: true }).click();
  await expect(page.getByRole("link", { name, exact: true })).toHaveCount(0);
  // Return the ephemeral container slot without deleting persistent evidence.
  expect((await page.request.post("/api/v2/sandbox/recycle")).ok()).toBeTruthy();
});
