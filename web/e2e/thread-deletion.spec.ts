import { expect, test } from "@playwright/test";

test.use({ channel: "msedge", launchOptions: { args: ["--disable-gpu"] } });
test("archived conversation deletion confirms, handles failure, and removes the selected thread", async ({ page }) => {
  let deleted = false, failure = false, attempts = 0;
  await page.route("**/api/v2/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "owner", username: "user" };
    if (path === "/api/v2/threads") body = deleted ? [] : [{ id: "archived1", title: "已归档研究", project_id: "p1", archived_at: "2026-10-18T00:00:00Z", updated_at: "2026-10-18T00:00:00Z" }];
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目" }];
    if (path.endsWith("/messages")) body = { messages: [], checkpoint_id: "cp", next_cursor: null };
    if (path.endsWith("/state")) body = { active_run: null, queue: [], interrupts: [], delivery: [] };
    if (path === "/api/v2/threads/archived1" && route.request().method() === "DELETE") {
      attempts++;
      if (failure) { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "暂时无法删除" }) }); return; }
      deleted = true; await route.fulfill({ status: 204 }); return;
    }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  await page.goto("/chat");
  await page.getByRole("button", { name: "已归档", exact: true }).click();
  await page.getByText("会话管理", { exact: true }).click();
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("button", { name: "删除会话", exact: true }).click();
  expect(attempts).toBe(0);
  failure = true;
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "删除会话", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "暂时无法删除" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "已归档研究" })).toBeVisible();
  failure = false;
  page.once("dialog", (dialog) => { expect(dialog.message()).toContain("已生成的 PDF 会保留"); return dialog.accept(); });
  await page.getByRole("button", { name: "删除会话", exact: true }).click();
  await expect(page.getByText("没有归档会话", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "已归档研究" })).toHaveCount(0);
  expect(attempts).toBe(2);
  await page.reload(); await expect(page.getByText("还没有研究会话", { exact: true })).toBeVisible();
});
