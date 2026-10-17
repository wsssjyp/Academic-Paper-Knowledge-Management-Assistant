import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE24_BROWSER_CHANNEL ?? "msedge" });

async function setup(page: Page, holdPrepare = false) {
  const fixture = {
    files: [{ path: "notes.txt", version: "v1", size_bytes: 5 }],
    rejectUpload: false, uploadedVersion: "", published: 0, prepared: false,
    instructions: { content: "", revision: null as string | null, published: null as { version: string } | null, notice: "项目指令不能覆盖系统权限。" },
    release: () => {},
  };
  const prepareGate = new Promise<void>((resolve) => { fixture.release = resolve; });
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目", current_version_id: "v1" }];
    if (path.endsWith("/draft")) body = { revision: 0, revision_id: "d0", base_version_id: "v1", main_file: "main.tex", files: { "main.tex": "Original paragraph" }, assets: {}, candidate_ids: [], conflicts: [] };
    if (path === "/api/v2/workspaces/p1/files") body = [{ path: "main.tex", content: "Original paragraph", version_id: "v1" }];
    if (path.endsWith("/compilations/latest")) body = { latest: null, last_successful: null };
    if (path === "/api/v2/sandbox/prepare") { fixture.prepared = true; if (holdPrepare) await prepareGate; body = { status: "warm", generation: 1, logical_id: "logical-u1" }; }
    if (path === "/api/v2/sandbox") body = { status: "warm", generation: 1, logical_id: "logical-u1" };
    if (path === "/api/v2/sandbox/files") {
      if (method === "DELETE") { fixture.files = []; body = { status: "deleted" }; } else body = fixture.files;
    }
    if (path.endsWith("/files/upload")) {
      fixture.uploadedVersion = request.postData() ?? "";
      if (fixture.rejectUpload) { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "File version changed; refresh before editing" }) }); return; }
      fixture.files = [{ path: "notes.txt", version: "v2", size_bytes: 7 }]; body = fixture.files[0];
    }
    if (path.endsWith("/files/rename")) { const input = request.postDataJSON(); expect(input.version).toBe("v2"); fixture.files[0].path = input.target; body = fixture.files[0]; }
    if (path.endsWith("/instructions")) {
      if (method === "PUT") { const input = request.postDataJSON(); fixture.instructions = { ...fixture.instructions, content: input.content, revision: "instruction-v1" }; }
      body = fixture.instructions;
    }
    if (path.endsWith("/instructions/publish")) { const input = request.postDataJSON(); expect(input).toEqual({ revision: "instruction-v1", confirmed: true }); fixture.published++; fixture.instructions.published = { version: "instruction-v1" }; body = fixture.instructions; }
    if (path.endsWith("/subtasks")) body = [{ id: "subtask-1", parent_run_id: "r1", status: "running", summary: "文献对比" }, { id: "subtask-2", parent_run_id: "r1", status: "failed", summary: "执行预算已耗尽" }];
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  return fixture;
}

async function openPanel(page: Page) {
  await page.goto("/draft?project_id=p1");
  await page.getByText("共享工作区 ·", { exact: false }).click();
}

test("draft editing remains available while asynchronous user prewarming is pending", async ({ page }) => {
  const fixture = await setup(page, true);
  await page.goto("/draft?project_id=p1");
  await expect.poll(() => fixture.prepared).toBe(true);
  const editor = page.getByLabel("LaTeX 代码编辑器");
  await expect(editor).toContainText("Original paragraph");
  await editor.click(); await page.keyboard.press("ControlOrMeta+a"); await page.keyboard.insertText("Human edit during prewarming");
  await expect(editor).toContainText("Human edit during prewarming");
  fixture.release();
  await expect(page.getByText("共享工作区 · 环境已就绪", { exact: true })).toBeVisible();
  await expect(editor).toContainText("Human edit during prewarming");
});

test("shared files show CAS conflicts and support versioned upload, rename and delete", async ({ page }) => {
  const fixture = await setup(page); await openPanel(page);
  await expect(page.getByRole("link", { name: "notes.txt", exact: true })).toHaveAttribute("href", /sandbox\/files\/download\?path=notes.txt/);
  page.on("dialog", (dialog) => dialog.accept());
  fixture.rejectUpload = true;
  await page.getByLabel("上传共享文件").setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("updated") });
  await expect(page.getByRole("alert").filter({ hasText: "File version changed" })).toBeVisible();
  expect(fixture.uploadedVersion).toContain('name="version"'); expect(fixture.uploadedVersion).toContain("v1");
  fixture.rejectUpload = false;
  await page.getByLabel("上传共享文件").setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("updated") });
  await expect(page.getByText("7 B", { exact: true })).toBeVisible();
  const panel = page.locator("details").filter({ has: page.locator("summary").filter({ hasText: "共享工作区 ·" }) });
  await panel.getByRole("button", { name: "重命名", exact: true }).click();
  await page.getByLabel("共享文件新路径").fill("renamed.txt");
  await page.getByRole("button", { name: "确认重命名", exact: true }).click();
  await expect(page.getByRole("link", { name: "renamed.txt", exact: true })).toBeVisible();
  await panel.getByRole("button", { name: "删除", exact: true }).click();
  await expect(page.getByRole("link", { name: "renamed.txt", exact: true })).toHaveCount(0);
});

test("instruction preview and publication require explicit confirmation; subtask states are visible", async ({ page }) => {
  const fixture = await setup(page); await openPanel(page);
  await expect(page.getByLabel("子任务状态")).toContainText("正在执行：文献对比");
  await expect(page.getByLabel("子任务状态")).toContainText("失败：执行预算已耗尽");
  await page.getByLabel("项目指令", { exact: true }).fill("# Writing rules\n\n**Cite sources**");
  const publish = page.getByRole("button", { name: "确认发布", exact: true });
  await expect(publish).toBeDisabled();
  await page.getByRole("button", { name: "预览", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Writing rules" })).toBeVisible();
  await page.getByRole("button", { name: "保存草稿", exact: true }).last().click();
  await expect(publish).toBeEnabled(); expect(fixture.published).toBe(0);
  page.once("dialog", (dialog) => dialog.dismiss()); await publish.click(); expect(fixture.published).toBe(0);
  page.once("dialog", (dialog) => dialog.accept()); await publish.click();
  await expect(page.getByText("已发布版本：instruction-v1", { exact: true })).toBeVisible(); expect(fixture.published).toBe(1);
  await page.reload(); await page.getByText("共享工作区 ·", { exact: false }).click();
  await expect(page.getByLabel("项目指令", { exact: true })).toHaveValue("# Writing rules\n\n**Cite sources**");
  await expect(page.getByText("已发布版本：instruction-v1", { exact: true })).toBeVisible();
});


test("manual preparation is available after recycling; unresolved reconciliation stays visible", async ({ page }) => {
  const fixture = await setup(page);
  let prepareCount = 0;
  await page.route("**/sandbox/prepare", async route => { prepareCount++; await route.fulfill({ json: { status: "warm" } }); });
  await page.route("**/sandbox/recycle", route => route.fulfill({ json: { status: "absent" } }));
  await page.route("**/sandbox/reconcile", route => route.fulfill({ json: { status: "unknown", retained_operation_ids: ["pending"] } }));
  await openPanel(page);
  await expect.poll(() => prepareCount).toBeGreaterThan(0);
  page.on("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "回收环境", exact: true }).click();
  const count = prepareCount;
  await page.getByRole("button", { name: "准备环境", exact: true }).click();
  await expect.poll(() => prepareCount).toBe(count + 1);
  await page.getByRole("button", { name: "协调恢复", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "仍有操作结果未知" })).toBeVisible();
  expect(fixture.published).toBe(0);
});
