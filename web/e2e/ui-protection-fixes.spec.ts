import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge" });
async function mock(page: Page) {
  const state = { user: "u1", loggedIn: true, logoutFails: true, loginHold: null as (() => void) | null, saving: null as (() => void) | null, saved: "server rules", revision: "i1", tests: 0 };
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) {
      if (!state.loggedIn) { await route.fulfill({ status: 401, json: { detail: "not logged in" } }); return; }
      body = { id: state.user, username: state.user };
    }
    if (path.endsWith("/auth/logout")) {
      if (state.logoutFails) { await route.fulfill({ status: 503, json: { detail: "offline" } }); return; }
      state.loggedIn = false; await route.fulfill({ status: 204 }); return;
    }
    if (path.endsWith("/auth/login")) { await new Promise<void>((resolve) => { state.loginHold = resolve; }); state.loggedIn = true; body = { id: state.user, username: state.user }; }
    if (path.endsWith("/settings/models")) body = { base_url: "https://example.test", profiles: { default: { model: "model-a", configured: true }, writing: { model: "model-b", configured: true } } };
    if (path.endsWith("/settings/models/test")) { state.tests++; const role = request.postDataJSON().role; body = { ok: false, role, error: role === "writing" ? "request timeout" : "invalid api key" }; }
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "Project One", current_version_id: "v1" }, { id: "p2", name: "Project Two", current_version_id: "v1" }];
    if (path.endsWith("/draft")) body = { revision: 1, revision_id: "d1", base_version_id: "v1", main_file: "main.tex", files: { "main.tex": "Original" }, assets: {}, candidate_ids: [], conflicts: [] };
    if (/\/workspaces\/[^/]+\/files$/.test(path)) body = [{ path: "main.tex", content: "Original", version_id: "v1" }];
    if (path.endsWith("/compilations/latest")) body = { latest: null, last_successful: null };
    if (path === "/api/v2/sandbox" || path.endsWith("/sandbox/prepare")) body = { status: "warm", logical_id: "s1", generation: 1 };
    if (path.endsWith("/instructions")) {
      if (request.method() === "PUT") { const input = request.postDataJSON(); await new Promise<void>((resolve) => { state.saving = resolve; }); state.saved = input.content; state.revision = "i2"; }
      body = { content: path.includes("/p2/") ? "project two rules" : state.saved, revision: state.revision, published: null, notice: "新任务生效" };
    }
    await route.fulfill({ json: body });
  });
  return state;
}

test("model failures and timeouts stay beside their role with diagnostic timestamps", async ({ page }) => {
  await mock(page); await page.goto("/settings");
  const roles = page.locator(".settings-role");
  await roles.first().getByRole("button", { name: "测试连通性" }).click();
  await expect(roles.first().getByRole("alert")).toContainText("连接失败");
  await expect(roles.first().getByRole("alert")).toHaveClass(/bg-rose-50/);
  await expect(roles.first().getByRole("alert")).toContainText("测试时间");
  await roles.last().getByRole("button", { name: "测试连通性" }).click();
  await expect(roles.last().getByRole("alert")).toContainText("连接超时");
  await expect(roles.first().getByRole("alert")).toContainText("invalid api key");
});

test("failed logout keeps the account visible and offers a real retry", async ({ page }) => {
  const state = await mock(page); await page.goto("/settings");
  await page.getByRole("button", { name: "退出登录", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "服务端会话尚未确认注销" })).toBeVisible();
  await expect(page.getByRole("button", { name: "退出登录", exact: true })).toBeVisible();
  await expect(page).toHaveURL(/settings/);
  state.logoutFails = false; await page.getByRole("button", { name: "重试退出" }).click();
  await expect(page).toHaveURL(/login/);
});

test("login can reveal the password and locks mode until it restores a safe destination", async ({ page }) => {
  const state = await mock(page); state.loggedIn = false; await page.goto("/login?next=%2Fsettings");
  await page.getByLabel("用户名", { exact: true }).fill("user"); await page.getByLabel("密码", { exact: true }).fill("password123");
  await page.getByRole("button", { name: "显示密码", exact: true }).click();
  await expect(page.getByLabel("密码", { exact: true })).toHaveAttribute("type", "text");
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await expect(page.getByRole("button", { name: "注册", exact: true })).toBeDisabled();
  await expect.poll(() => !!state.loginHold).toBe(true); state.loginHold!();
  await expect(page).toHaveURL(/settings/);
});

test("instructions retain local edits across project switches and pending saves", async ({ page }) => {
  const state = await mock(page); await page.goto("/draft?project_id=p1");
  await page.getByText("共享工作区 ·", { exact: false }).click();
  const instructions = page.getByLabel("项目指令", { exact: true });
  await expect(instructions).toHaveValue("server rules");
  const panel = page.locator("details").filter({ has: instructions }).first();
  await expect(panel.getByRole("button", { name: "保存草稿", exact: true })).toBeDisabled();
  await instructions.fill("local project one");
  page.once("dialog", (dialog) => dialog.dismiss()); await page.getByText("共享工作区 ·", { exact: false }).click();
  await expect(instructions).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept()); await page.getByRole("combobox", { name: "论文项目" }).selectOption("p2");
  await expect(instructions).toHaveValue("project two rules");
  await page.getByRole("combobox", { name: "论文项目" }).selectOption("p1");
  await expect(instructions).toHaveValue("local project one");
  await panel.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect.poll(() => !!state.saving).toBe(true);
  await instructions.fill("new edit while saving"); state.saving!();
  await expect(instructions).toHaveValue("new edit while saving");
  await expect(page.getByText("项目指令有未保存更改", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("paper-assistant:instructions:u1:p1"))).toContain("new edit while saving");
});


test("instruction drafts are isolated by account and project", async ({ page }) => {
  const state = await mock(page);
  await page.goto("/settings");
  await page.evaluate(() => {
    localStorage.setItem("paper-assistant:instructions:u1:p1", JSON.stringify({ content: "private user one", revision: "i1" }));
    localStorage.setItem("paper-assistant:instructions:u2:p2", JSON.stringify({ content: "other project", revision: "i1" }));
  });
  state.user = "u2";
  await page.goto("/draft?project_id=p1");
  await page.getByText("共享工作区 ·", { exact: false }).click();
  await expect(page.getByLabel("项目指令", { exact: true })).toHaveValue("server rules");
  await page.getByLabel("项目指令", { exact: true }).fill("private user two");
  expect(await page.evaluate(() => localStorage.getItem("paper-assistant:instructions:u1:p1"))).toContain("private user one");
  expect(await page.evaluate(() => localStorage.getItem("paper-assistant:instructions:u2:p1"))).toContain("private user two");
});

test("role diagnostics remain readable at desktop, tablet, and phone widths", async ({ page }) => {
  await mock(page); await page.goto("/settings");
  await page.locator(".settings-role").first().getByRole("button", { name: "测试连通性" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "invalid api key" })).toBeVisible();
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `test-results/ui-protection-settings-${width}.png`, fullPage: true });
  }
});
