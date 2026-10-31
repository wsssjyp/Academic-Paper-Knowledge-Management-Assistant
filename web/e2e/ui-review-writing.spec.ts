import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge" });

async function setup(page: Page, enabled = false) {
  const original = { "main.tex": "Original paragraph\nSecond line", "chapter.tex": "Chapter text" };
  const fixture = { draft: { revision: 0, revision_id: "d0", base_version_id: "v1", main_file: "main.tex", files: { ...original }, assets: {}, candidate_ids: [], conflicts: [] }, saves: 0, accepts: 0, compilations: [] as Record<string, unknown>[], saveStatus: 200 };
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目", current_version_id: "v1" }];
    if (path.endsWith("/sandbox") || path.endsWith("/sandbox/prepare")) body = { status: enabled ? "ready" : "disabled" };
    if (path.endsWith("/instructions")) body = { content: "Instructions", revision: 1, published: null, notice: "用于新任务" };
    if (path.endsWith("/files")) body = Object.entries(original).map(([path, content]) => ({ path, content, version_id: "v1" }));
    if (path.endsWith("/draft")) {
      if (request.method() === "PUT") {
        fixture.saves++;
        if (fixture.saveStatus !== 200) { await route.fulfill({ status: fixture.saveStatus, json: { detail: fixture.saveStatus === 409 ? "Draft revision changed" : "Permission denied" } }); return; }
        const input = request.postDataJSON();
        fixture.draft = { ...fixture.draft, ...input, revision: fixture.draft.revision + 1 };
      }
      body = fixture.draft;
    }
    if (path.endsWith("/draft/accept")) { fixture.accepts++; body = { version_id: "v2", draft: { ...fixture.draft, base_version_id: "v2" } }; }
    if (path.endsWith("/compilations/latest")) body = { latest: null, last_successful: null };
    if (path.endsWith("/compilations")) { fixture.compilations.push(request.postDataJSON()); body = { id: "c1", thread_id: "t1", done: false, status: "queued", output: null }; }
    if (path.includes("/compilations/c1")) body = { id: "c1", thread_id: "t1", done: false, status: "queued", output: null };
    await route.fulfill({ json: body });
  });
  return fixture;
}

async function edit(page: Page, text: string) {
  await page.getByLabel("LaTeX 代码编辑器").click();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.insertText(text);
}

test("unchanged draft actions are disabled and Ctrl+S saves a changed revision", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await expect(page.getByRole("button", { name: "保存草稿", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "放弃变更", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "编译 PDF", exact: true })).toBeDisabled();
  await edit(page, "Edited paragraph"); await page.keyboard.press("ControlOrMeta+s");
  await expect.poll(() => fixture.saves).toBe(1);
  await expect(page.getByRole("button", { name: "保存草稿", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "放弃变更", exact: true })).toBeEnabled();
});

test("formal acceptance previews actual text changes and requires a separate confirmation", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible(); await edit(page, "Reviewed text");
  await page.getByRole("button", { name: "接受为正式版本", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "审阅正式版本变更" });
  await expect(dialog).toContainText("Original"); await expect(dialog).toContainText("Reviewed");
  await expect(dialog).toContainText("main.tex"); expect(fixture.accepts).toBe(0);
  await dialog.getByRole("button", { name: "确认接受全部变更" }).click();
  await expect.poll(() => fixture.accepts).toBe(1);
});

test("compile saves the pinned revision and asks for explicit scope before dispatch", async ({ page }) => {
  const fixture = await setup(page, true); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible(); await edit(page, "Compile this text");
  page.once("dialog", async (dialog) => { expect(dialog.message()).toContain("草稿修订 1"); expect(dialog.message()).toContain("main.tex"); await dialog.accept(); });
  await page.getByRole("button", { name: "编译 PDF", exact: true }).click();
  await expect.poll(() => fixture.compilations.length).toBe(1);
  expect(fixture.compilations[0]).toMatchObject({ draft_revision: 1, main_file: "main.tex" });
  expect(fixture.compilations[0].idempotency_key).toBeTruthy();
});

test("only revision conflicts offer merge recovery", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible(); await edit(page, "Local text");
  fixture.saveStatus = 403;
  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Permission denied" })).toContainText("Permission denied");
  await expect(page.getByRole("button", { name: "读取最新修订并合并" })).toHaveCount(0);
  fixture.saveStatus = 409;
  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect(page.getByRole("button", { name: "读取最新修订并合并" })).toBeVisible();
});

test("file switching preserves undo and selected lines populate writing authorization", async ({ page }) => {
  await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible(); await edit(page, "Changed main");
  await page.getByLabel("项目文件树").getByRole("button", { name: "chapter.tex", exact: true }).click();
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Chapter text");
  await page.getByLabel("项目文件树").getByRole("button", { name: "★ main.tex", exact: true }).click();
  await page.getByLabel("LaTeX 代码编辑器").click(); await page.keyboard.press("ControlOrMeta+z");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Original paragraph");
  await page.keyboard.press("ControlOrMeta+a");
  await page.getByRole("button", { name: "让助手修改选中内容", exact: true }).click();
  await expect(page.getByLabel("写作起始行")).toHaveValue("1");
  await expect(page.getByLabel("写作结束行")).toHaveValue("2");
});

test("narrow embedded chat uses its selector without a dead conversation drawer", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await page.getByRole("button", { name: "项目对话", exact: true }).click();
  const chat = page.getByLabel("写作项目对话");
  await expect(chat.getByLabel("项目研究会话")).toBeVisible();
  await expect(chat.getByRole("button", { name: "会话列表", exact: true })).toHaveCount(0);
  await chat.getByRole("button", { name: "收起", exact: true }).click();
  await expect(chat).toHaveCount(0);
});

test("unknown compile submission keeps its idempotency key for an explicit retry", async ({ page }) => {
  await setup(page, true);
  const requests: Record<string, unknown>[] = [];
  await page.route("**/compilations", async (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) await route.abort("failed");
    else await route.fulfill({ json: { id: "c1", thread_id: "t1", done: false, status: "queued", output: null } });
  });
  await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  page.on("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "编译 PDF", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: /fetch|network|网络/i })).toBeVisible();
  expect(requests).toHaveLength(1);
  await page.getByRole("button", { name: "编译 PDF", exact: true }).click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[0].idempotency_key).toBe(requests[1].idempotency_key);
  expect(requests[1]).toMatchObject({ confirmed: true, draft_revision: 0, main_file: "main.tex" });
});
