import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE23_BROWSER_CHANNEL ?? "msedge" });
const date = "2026-10-16T00:00:00Z";
const initial = "\\documentclass{article}\n\\begin{document}\nOriginal paragraph\n\\end{document}";
type Draft = { revision: number; revision_id: string; base_version_id: string; main_file: string; files: Record<string, string>; assets: Record<string, never>; candidate_ids: string[]; conflicts: Array<Record<string, unknown>> };
async function setup(page: Page) {
  const fixture = {
    draft: { revision: 0, revision_id: "d0", base_version_id: "v1", main_file: "main.tex", files: { "main.tex": initial }, assets: {}, candidate_ids: [], conflicts: [] } as Draft,
    formal: { "main.tex": initial } as Record<string, string>, candidates: [] as Array<Record<string, unknown>>, rejectSave: false, collision: false, compileFailure: false, lastSuccessful: null as Record<string, unknown> | null, runInput: null as Record<string, unknown> | null,
    compilation: null as Record<string, unknown> | null, compileInput: null as Record<string, unknown> | null,
  };
  function revision(changes: Partial<Draft>) { fixture.draft = { ...fixture.draft, ...changes, revision: fixture.draft.revision + 1, revision_id: `d${fixture.draft.revision + 1}` }; return fixture.draft; }
  const completed = () => ({ id: "compile1", thread_id: "compile-thread", status: "succeeded", done: true, delivered: true, state: {}, error: null, input: {}, output: { summary: "PDF generated", compile: { draft_revision: fixture.compileInput!.draft_revision, main_file: "main.tex", output: "latexmk finished", diagnostics: [] }, artifacts: [{ artifact_id: "pdf1", name: "main.pdf", media_type: "application/pdf" }, { artifact_id: "zip1", name: "source.zip", media_type: "application/zip" }] } });
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目", current_version_id: fixture.draft.base_version_id }];
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "项目写作", project_id: "p1", metadata: {}, updated_at: date }];
    if (path.endsWith("/materials")) body = [{ id: "mat1", filename: "notes.pdf", size_bytes: 1024 }];
    if (path.endsWith("/state")) body = { active_run: null, queue: [], delivery: [], interrupts: [] };
    if (path.endsWith("/messages")) body = { messages: [], checkpoint_id: "cp1", next_cursor: null };
    if (path.endsWith("/files")) body = Object.entries(fixture.formal).map(([path, content]) => ({ path, content, version_id: fixture.draft.base_version_id }));
    if (path.endsWith("/draft")) {
      if (method === "PUT") {
        const data = request.postDataJSON();
        if (fixture.rejectSave || data.base_revision !== fixture.draft.revision) { fixture.rejectSave = false; await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: { message: "Draft revision changed" } }) }); return; }
        body = revision({ files: data.files, assets: data.assets, main_file: data.main_file, conflicts: [] });
      } else body = fixture.draft;
    }
    if (path.endsWith("/candidates")) body = fixture.candidates;
    if (path.endsWith("/draft/merge-candidate")) {
      const candidate = fixture.candidates.find((item) => item.id === request.postDataJSON().candidate_id)!;
      body = revision({ candidate_ids: [...fixture.draft.candidate_ids, String(candidate.id)], ...(fixture.collision ? { conflicts: [{ path: "main.tex", candidate_id: candidate.id, base: initial, current: fixture.draft.files["main.tex"], incoming: candidate.content }] } : { files: { ...fixture.draft.files, "main.tex": String(candidate.content) } }) });
    }
    if (path.endsWith("/draft/imports")) body = { import_id: "i1", files: [{ path: "main.tex", kind: "text", size_bytes: 100, overwrite: true }, { path: "refs.bib", kind: "text", size_bytes: 20, overwrite: false }], tex_files: ["main.tex"], requires_main_file: false };
    if (path.endsWith("/imports/i1/confirm")) body = revision({ files: { "main.tex": initial.replace("Original paragraph", "Imported paragraph"), "refs.bib": "@article{demo,title={Demo}}" } });
    if (path.endsWith("/draft/accept")) { fixture.formal = { ...fixture.draft.files }; for (const candidate of fixture.candidates) candidate.status = "accepted"; body = { version_id: "v2", draft: revision({ base_version_id: "v2", candidate_ids: [], conflicts: [] }) }; }
    if (path.endsWith("/draft/rebase")) body = revision({});
    if (path.endsWith("/draft/discard")) body = revision({ files: { ...fixture.formal }, candidate_ids: [], conflicts: [] });
    if (path.endsWith("/threads/t1/runs")) { fixture.runInput = request.postDataJSON(); fixture.candidates = [{ id: "c1", path: "main.tex", status: "pending", content: fixture.draft.files["main.tex"].replace("\\end{document}", "Agent section\n\\end{document}"), base_version_id: "v1", missing_facts: [], source_ids: [] }]; body = { id: "r1", thread_id: "t1", status: "queued", done: false, delivered: false, state: {}, input: {}, output: null, error: null }; }
    if (path.endsWith("/runs/r1")) body = { id: "r1", thread_id: "t1", status: "queued", done: false, delivered: false, state: {}, input: {}, output: null, error: null };
    if (path.endsWith("/compilations")) { fixture.compileInput = request.postDataJSON(); fixture.compilation = fixture.compileFailure ? { ...completed(), status: "failed", error: "Missing package", output: { compile: { draft_revision: fixture.compileInput!.draft_revision, output: "! missing package", diagnostics: [{ path: "main.tex", line: 3, message: "Missing package" }] }, artifacts: [{ artifact_id: "zip2", name: "source.zip", media_type: "application/zip" }] } } : completed(); if (!fixture.compileFailure) fixture.lastSuccessful = fixture.compilation; body = { ...fixture.compilation, status: "running", done: false, delivered: false, output: null }; }
    if (path.endsWith("/compilations/compile1")) body = fixture.compilation;
    if (path.endsWith("/compilations/latest")) body = { latest: fixture.compilation, last_successful: fixture.lastSuccessful };
    if (path.includes("/memory/achievement")) body = { revision: 1, project_id: "p1", content: "项目笔记", sync_status: "synced", update_jobs: [], sources: {} };
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    if (path.includes("/artifacts/")) { await route.fulfill({ contentType: "application/pdf", body: "%PDF-1.4\n%%EOF" }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  return fixture;
}
async function edit(page: Page, text: string) { const editor = page.getByLabel("LaTeX 代码编辑器"); await editor.click(); await page.keyboard.press("ControlOrMeta+a"); await page.keyboard.insertText(text); }

test("chat compilation appears in draft without reload, preserves edits, and survives refresh", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await edit(page, initial.replace("Original paragraph", "Unsaved human text"));
  const compiled = { id: "chat-run", thread_id: "t1", kind: "agent_compile", source_kind: "agent", status: "completed", done: true, delivered: true, state: {}, error: null,
    output: { compile: { draft_revision: 0, main_file: "main.tex", output: "LaTeX completed", diagnostics: [] }, artifacts: [{ artifact_id: "chat-pdf", name: "thesis-preview.pdf", media_type: "application/pdf" }] } };
  fixture.compilation = compiled; fixture.lastSuccessful = compiled;
  await expect(page.getByRole("link", { name: "下载 PDF", exact: true })).toHaveAttribute("href", /chat-pdf/);
  await expect(page.getByTitle("论文 PDF 预览")).toHaveAttribute("src", /chat-pdf/);
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Unsaved human text");
  await expect(page.getByText("预览不是最新草稿", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await page.reload();
  await expect(page.getByTitle("论文 PDF 预览")).toHaveAttribute("src", /chat-pdf/);
  await page.screenshot({ path: "test-results/chat-pdf-in-draft.png", fullPage: true });
});

test("uploaded template replaces default files and becomes the main file", async ({ page }) => {
  const fixture = await setup(page);
  await page.route("**/draft/imports", route => route.fulfill({ json: {
    import_id: "i1", files: [{ path: "template.tex", kind: "text", size_bytes: 100, overwrite: false }],
    tex_files: ["template.tex"], requires_main_file: false, replaceable_defaults: ["main.tex"],
  } }));
  await page.route("**/imports/i1/confirm", async route => {
    const payload = route.request().postDataJSON();
    expect(payload.replace_defaults).toBe(true);
    expect(payload.main_file).toBe("template.tex");
    fixture.draft = { ...fixture.draft, revision: 1, main_file: "template.tex", files: { "template.tex": "Uploaded template" } };
    await route.fulfill({ json: fixture.draft });
  });
  await page.goto("/draft?project_id=p1");
  await page.getByLabel("导入项目文件", { exact: true }).setInputFiles({ name: "template.tex", mimeType: "text/plain", buffer: Buffer.from("Uploaded template") });
  const dialog = page.getByLabel("确认项目文件导入");
  await expect(dialog.getByRole("checkbox", { name: "替换默认模板文件", exact: false })).toBeChecked();
  await expect(dialog.getByLabel("导入主文件").locator('option[value="main.tex"]')).toHaveCount(0);
  await dialog.getByRole("button", { name: "确认导入", exact: true }).click();
  await expect(page.getByLabel("主文件", { exact: true })).toHaveValue("template.tex");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Uploaded template");
  await expect(page.getByLabel("项目文件树").getByRole("button", { name: /main\.tex/ })).toHaveCount(0);
  await page.reload();
  await expect(page.getByLabel("主文件", { exact: true })).toHaveValue("template.tex");
});

test("template font files are selectable and filename repairs are disclosed before confirmation", async ({ page }) => {
  await setup(page);
  await page.route("**/draft/imports", route => route.fulfill({ json: {
    import_id: "i1", files: [
      { path: "template.tex", kind: "text", size_bytes: 100, overwrite: false },
      { path: "SimSun/SIMSUN.TTC", kind: "asset", size_bytes: 1024, overwrite: false },
    ], tex_files: ["template.tex"], requires_main_file: false,
    font_corrections: [{ path: "template.tex", original: "SimSun.ttc", replacement: "SIMSUN.TTC" }],
  } }));
  await page.goto("/draft?project_id=p1");
  const input = page.getByLabel("导入项目文件", { exact: true });
  await expect(input).toHaveAttribute("accept", /\.ttf,\.ttc,\.otf/);
  await input.setInputFiles({ name: "ecust_master_thesis.zip", mimeType: "application/zip", buffer: Buffer.from("fixture") });
  const dialog = page.getByLabel("确认项目文件导入");
  await expect(dialog).toContainText("SimSun/SIMSUN.TTC");
  await expect(dialog).toContainText("SimSun.ttc → SIMSUN.TTC");
  await expect(dialog.getByLabel("导入主文件")).toHaveValue("template.tex");
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  await expect(dialog).toBeHidden();
});

test("import, edit, save before Agent task, review candidate, accept and refresh", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Original paragraph");
  await page.getByLabel("导入项目文件", { exact: true }).setInputFiles({ name: "main.tex", mimeType: "text/plain", buffer: Buffer.from(initial) });
  await page.getByLabel("确认项目文件导入").getByRole("checkbox").check(); await page.getByRole("button", { name: "确认导入", exact: true }).click();
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Imported paragraph");
  const local = initial.replace("Original paragraph", "Human edited paragraph"); await edit(page, local);
  await page.getByRole("button", { name: "项目对话", exact: true }).click();
  await page.getByRole("button", { name: "引用材料", exact: false }).click(); await page.getByRole("checkbox", { name: "notes.pdf", exact: false }).check(); await page.getByLabel("关闭辅助面板").click();
  await page.getByLabel("研究消息").fill("扩写当前段落"); await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => fixture.runInput?.draft_revision).toBe(2); expect(fixture.draft.files["main.tex"]).toContain("Human edited paragraph"); expect(fixture.runInput?.attachment_ids).toEqual(["mat1"]);
  await page.getByLabel("写作项目对话").getByRole("button", { name: "收起", exact: true }).click();
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Agent section");
  await expect(page.locator(".cm-agent-change")).not.toHaveCount(0);
  await expect(page.locator(".cm-human-change").filter({ hasText: "Human edited" })).not.toHaveCount(0);
  await expect(page.getByRole("button", { name: "编译 PDF", exact: true })).toBeDisabled();
  expect(fixture.compileInput).toBeNull();
  await page.screenshot({ path: "test-results/phase23-draft-desktop.png", fullPage: true });
  await page.getByRole("button", { name: "接受为正式版本", exact: true }).click(); await page.getByRole("dialog", { name: "审阅正式版本变更" }).getByRole("button", { name: "确认接受全部变更" }).click(); await expect(page.getByRole("status")).toContainText("所有文件已整体接受");
  expect(fixture.formal["refs.bib"]).toContain("@article"); expect(fixture.formal["main.tex"]).toContain("Agent section");
  await page.reload(); await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Human edited paragraph"); await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Agent section");
});

test("new candidates never replace unsaved input; overlapping edits require an explicit choice", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1"); await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await edit(page, "Human unsaved content"); fixture.collision = true;
  fixture.candidates = [{ id: "c1", path: "main.tex", status: "pending", content: "Incoming Agent content", missing_facts: [], source_ids: [] }];
  await expect(page.getByText("收到 1 个新候选", { exact: false })).toBeVisible(); await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Human unsaved content");
  await page.getByRole("button", { name: "保存并合并候选" }).click(); await expect(page.getByLabel("草稿冲突")).toBeVisible();
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Human unsaved content"); await page.getByRole("button", { name: "保留当前", exact: true }).click(); await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect.poll(() => fixture.draft.conflicts.length).toBe(0); expect(fixture.draft.files["main.tex"]).toBe("Human unsaved content");
});

test("save conflicts preserve editor content and can be rebased", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1"); await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  await edit(page, "Local content must survive"); fixture.rejectSave = true;
  await page.getByRole("button", { name: "保存草稿", exact: true }).click(); await expect(page.getByRole("alert").filter({ hasText: "Draft revision changed" })).toContainText("Draft revision changed"); await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Local content must survive");
  await page.getByRole("button", { name: "读取最新修订并合并" }).click(); await page.getByRole("button", { name: "保存草稿", exact: true }).click(); await expect.poll(() => fixture.draft.files["main.tex"]).toBe("Local content must survive");
});

test("narrow workspace switches code and PDF tabs", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 }); await setup(page); await page.goto("/draft?project_id=p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible(); await page.getByRole("button", { name: "PDF", exact: true }).click(); await expect(page.getByLabel("代码区域", { exact: true })).toBeHidden(); await expect(page.getByLabel("PDF 预览", { exact: true })).toBeVisible();
  await page.screenshot({ path: "test-results/phase23-draft-mobile.png", fullPage: true });
});


test("historical compilation failure preserves the last PDF while manual compile is unavailable", async ({ page }) => {
  await setup(page);
  const success = { id: "old-success", status: "completed", done: true, output: { compile: { draft_revision: 0 }, artifacts: [{ artifact_id: "pdf1", media_type: "application/pdf" }] } };
  const failure = { id: "old-failure", status: "failed", done: true, error: "Missing package", output: { compile: { diagnostics: [{ path: "main.tex", line: 3, message: "Missing package" }] } } };
  await page.route("**/compilations/latest", route => route.fulfill({ json: { latest: failure, last_successful: success } }));
  await page.goto("/draft?project_id=p1");
  await expect(page.getByRole("button", { name: "编译 PDF", exact: true })).toBeDisabled();
  await expect(page.getByText("本次编译失败", { exact: false })).toBeVisible();
  await expect(page.getByRole("link", { name: "下载 PDF", exact: true })).toHaveAttribute("href", /pdf1/);
  await edit(page, initial.replace("Original paragraph", "New paragraph"));
  await expect(page.getByText("预览不是最新草稿", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "main.tex:3 · Missing package" }).click();
  await expect(page.getByLabel("LaTeX 代码编辑器")).toBeFocused();
});

test("typing while a candidate merge is in flight survives the server response", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/draft?project_id=p1"); await expect(page.getByLabel("LaTeX 代码编辑器")).toBeVisible();
  let release: (() => void) | undefined; let started = false;
  await page.route("**/draft/merge-candidate", async (route) => {
    started = true; await new Promise<void>((resolve) => { release = resolve; });
    fixture.draft = { ...fixture.draft, revision: 1, candidate_ids: ["c1"], files: { "main.tex": "Agent content" } };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(fixture.draft) });
  });
  fixture.candidates = [{ id: "c1", path: "main.tex", status: "pending", content: "Agent content", missing_facts: [], source_ids: [] }];
  await expect.poll(() => started).toBe(true); await edit(page, "Human typed during merge"); release!();
  await expect(page.getByText("本地未保存内容已保留", { exact: false })).toBeVisible(); await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Human typed during merge");
});
