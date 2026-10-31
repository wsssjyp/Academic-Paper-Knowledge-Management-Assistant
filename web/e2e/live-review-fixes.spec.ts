import { expect, test, type Page } from "@playwright/test";

const date = "2026-10-26T10:00:00Z";
const thread = (id: string) => ({ id, title: `会话 ${id}`, project_id: "project1", metadata: {}, updated_at: date });
const profile = (value: string) => ({ directions: [value], methods: [], datasets: [], constraints: "" });
async function setup(page: Page) {
  const writes: Array<{ path: string; data: Record<string, unknown> }> = [];
  const fixture = { values: { global: "全局方向", t1: "方向一", t2: "方向二" }, fail: false };
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    const tid = url.searchParams.get("thread_id");
    let body: unknown = [];
    if (request.method() !== "GET") writes.push({ path, data: request.postDataJSON() ?? {} });
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "researcher", display_name: "研究者" };
    if (path === "/api/v2/workspaces") body = [{ id: "project1", name: "研究项目" }];
    if (path === "/api/v2/threads") body = [thread("t1"), thread("t2")];
    if (path === "/api/v2/profile") {
      if (fixture.fail) { await route.fulfill({ status: 500, body: "Internal Server Error" }); return; }
      if (request.method() === "PUT") {
        const data = request.postDataJSON();
        const key = data.scope === "global" ? "global" : data.thread_id as "t1" | "t2";
        fixture.values[key as keyof typeof fixture.values] = data.profile.directions.join(", ");
        body = { status: "saved" };
      } else body = { global_profile: profile(fixture.values.global), thread_profile: tid ? profile(fixture.values[tid as "t1" | "t2"]) : {}, summary: {} };
    }
    if (path.endsWith("/profile/suggestions")) body = { suggestions: tid === "t1" ? [{ id: "suggestion1", field: "methods", value: ["PPCR"], reason: "会话内建议" }] : [] };
    if (path.endsWith("/suggestion1/apply")) body = { status: "applied" };
    if (path.endsWith("/messages")) body = { messages: [], checkpoint_id: "cp1", next_cursor: null };
    if (path.endsWith("/state")) body = { active_run: null, queue: [], delivery: [], interrupts: [] };
    if (path === "/api/v2/sandbox" || path === "/api/v2/sandbox/prepare") body = { status: "disabled" };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  return { fixture, writes };
}

test("profile edits and suggestions are bound to the selected conversation", async ({ page }) => {
  const { writes } = await setup(page);
  await page.goto("/profile");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("全局方向");
  await page.getByRole("button", { name: "指定会话", exact: true }).click();
  await expect(page.getByRole("button", { name: "保存画像", exact: true })).toBeDisabled();
  await page.getByLabel("画像所属会话").selectOption("t1");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("方向一");
  await page.getByRole("button", { name: "应用", exact: true }).click();
  await expect.poll(() => writes.some((item) => item.path.endsWith("/suggestion1/apply") && item.data.thread_id === "t1")).toBe(true);
  await expect(page.getByRole("button", { name: "保存画像", exact: true })).toBeEnabled();
  await page.getByLabel("研究方向", { exact: true }).fill("会话一的新方向");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect(page.getByRole("status")).toHaveText("已保存");
  expect(writes.find((item) => item.path === "/api/v2/profile")?.data).toMatchObject({ scope: "thread", thread_id: "t1", profile: { directions: ["会话一的新方向"] } });
  await page.getByLabel("画像所属会话").selectOption("t2");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("方向二");
  await page.getByRole("button", { name: "全局", exact: true }).click();
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("全局方向");
});

test("failed profile loads cannot overwrite saved data and can be retried", async ({ page }) => {
  const { fixture, writes } = await setup(page); fixture.fail = true;
  await page.goto("/profile");
  await expect(page.getByRole("alert").filter({ hasText: "画像加载失败" })).toBeVisible();
  await expect(page.getByRole("button", { name: "保存画像", exact: true })).toBeDisabled();
  await expect(page.getByLabel("研究方向", { exact: true })).toBeDisabled();
  fixture.fail = false;
  await page.getByRole("button", { name: "重试加载", exact: true }).click();
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("全局方向");
  expect(writes).toHaveLength(0);
});

test("profile scope changes preserve unsaved input when declined", async ({ page }) => {
  await setup(page); await page.goto("/profile");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("全局方向");
  await page.getByLabel("研究方向", { exact: true }).fill("尚未保存的全局偏好");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("button", { name: "指定会话", exact: true }).click();
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("尚未保存的全局偏好");
  await expect(page.getByLabel("画像所属会话")).toHaveCount(0);
});

test("late conversation profile responses cannot replace the current selection", async ({ page }) => {
  await setup(page);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/v2/profile?thread_id=t1", async (route) => { await gate; await route.fulfill({ json: { global_profile: {}, thread_profile: profile("迟到的方向一") } }); });
  await page.goto("/profile"); await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("全局方向");
  await page.getByRole("button", { name: "指定会话", exact: true }).click();
  await page.getByLabel("画像所属会话").selectOption("t1");
  await page.getByLabel("画像所属会话").selectOption("t2");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("方向二");
  const oldResponse = page.waitForResponse((response) => response.url().endsWith("/profile?thread_id=t1"));
  release();
  await (await oldResponse).finished();
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("方向二");
});

test("historical planning calls produce one truthful timeline after refresh", async ({ page }) => {
  await setup(page);
  const call = { id: "c1", name: "plan_research_task", args: { goal: "仅回答问题" } };
  const messages = [{ id: "user1", role: "user", content: "你好", metadata: { run_id: "r1" } }, { id: "call1", role: "assistant", content: "", tool_calls: [call], metadata: { run_id: "r1" } }, { id: "tool1", role: "tool", content: "{}", tool_call_id: "c1", metadata: { run_id: "r1" } }, { id: "answer1", role: "assistant", content: "这是研究助手的回答。", metadata: { run_id: "r1" } }];
  let events: unknown[] = [{ id: 1, run_id: "r1", seq: 1, type: "tool.finished", payload: { tool_name: "plan_research_task", tool_call_id: "c1", action: "tool", status: "ok" }, created_at: date }];
  await page.route("**/api/v2/threads", (route) => route.fulfill({ json: [thread("t1")] }));
  await page.route("**/messages?latest=true", (route) => route.fulfill({ json: { messages, checkpoint_id: "cp1", next_cursor: null } }));
  await page.route("**/runs/r1/events", (route) => route.fulfill({ json: events }));
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线")).toHaveCount(1);
  await expect(page.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
  await expect(page.getByText("论文库检索完成", { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.getByLabel("研究时间线")).toHaveCount(1);
  await expect(page.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
  events = [];
  await page.reload();
  await expect(page.getByLabel("研究时间线")).toHaveCount(1);
  await expect(page.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
});

test("checkpoint-only unfinished runs keep their process visible", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/threads", (route) => route.fulfill({ json: [thread("t1")] }));
  await page.route("**/messages?latest=true", (route) => route.fulfill({ json: { messages: [{ id: "call1", role: "assistant", content: "", tool_calls: [{ id: "c1", name: "plan_research_task", args: {} }], metadata: { run_id: "r1" } }], checkpoint_id: "cp1", next_cursor: null } }));
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线")).toHaveCount(1);
  await expect(page.getByText("正在规划研究任务", { exact: true })).toBeVisible();
  await expect(page.getByText("正在检索论文库", { exact: true })).toHaveCount(0);
});

test("graph handles legacy paper nodes and readable edge labels", async ({ page }) => {
  await setup(page);
  await page.route("**/papers/paper1/graph?depth=2", (route) => route.fulfill({ json: { paper: { paper_id: "paper1", title: "真实论文标题" }, nodes: [{ paper_id: "paper1", title: "真实论文标题" }, { type: "Method", name: "PPCR" }], edges: [{ type: "PROPOSES", source: "paper1", target: "PPCR" }] } }));
  await page.goto("/graph?paper_id=paper1");
  await expect(page.getByRole("link", { name: "真实论文标题", exact: true })).toHaveAttribute("href", "/library/paper1");
  await expect(page.getByText("真实论文标题", { exact: true })).toHaveCount(2);
  await expect(page.getByText("提出", { exact: true })).toBeVisible();
  await expect(page.getByText("[object Object]", { exact: false })).toHaveCount(0);
});

test("method names already provided by the API are searchable", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/papers", (route) => route.fulfill({ json: [{ paper_id: "paper1", title: "Cross-modal reasoning", authors: ["Research Author"], tags: { directions: [], proposed_methods: ["PPCR"], compared_methods: ["GLaMM"] }, status: "ready" }] }));
  await page.goto("/library");
  for (const term of ["PPCR", "GLaMM"]) { await page.getByRole("searchbox", { name: "搜索论文" }).fill(term); await expect(page.getByRole("link", { name: "Cross-modal reasoning" })).toBeVisible(); }
  await expect(page.getByText("已索引", { exact: true })).toBeVisible();
});

test("normalized graph nodes keep paper links and backend labels", async ({ page }) => {
  await setup(page);
  await page.route("**/papers/paper1/graph?depth=2", (route) => route.fulfill({ json: { paper: { paper_id: "paper1", title: "归一化论文" }, nodes: [{ id: "Paper:paper1", paper_id: "paper1", type: "Paper", label: "归一化论文" }, { id: "Method:PPCR", type: "Method", label: "PPCR" }], edges: [{ type: "PROPOSES", source: "paper1", target: "PPCR", source_label: "归一化论文", target_label: "PPCR" }] } }));
  await page.goto("/graph?paper_id=paper1");
  await expect(page.getByRole("link", { name: "归一化论文", exact: true })).toHaveAttribute("href", "/library/paper1");
  await expect(page.getByText("归一化论文", { exact: true })).toHaveCount(2);
  await expect(page.getByText("[object Object]", { exact: false })).toHaveCount(0);
});

test("PDF preview offers a persistent browser-independent fallback without enabling compilation", async ({ page }) => {
  await setup(page);
  const draft = { revision: 1, base_version_id: "v1", main_file: "main.tex", files: { "main.tex": "\\documentclass{article}\n\\begin{document}\nTest\n\\end{document}" }, assets: {}, candidate_ids: [], conflicts: [] };
  const result = { id: "compile1", status: "completed", done: true, delivered: true, output: { compile: { draft_revision: 1 }, artifacts: [{ artifact_id: "pdf1", name: "test.pdf", media_type: "application/pdf" }] } };
  await page.route("**/workspaces/project1/draft", (route) => route.fulfill({ json: draft }));
  await page.route("**/workspaces/project1/files", (route) => route.fulfill({ json: [{ path: "main.tex", content: draft.files["main.tex"] }] }));
  await page.route("**/compilations/latest", (route) => route.fulfill({ json: { latest: result, last_successful: result } }));
  await page.route("**/api/v2/artifacts/pdf1", (route) => route.fulfill({ contentType: "application/pdf", body: "%PDF-1.4\n%%EOF" }));
  await page.goto("/draft?project_id=project1");
  await expect(page.getByRole("link", { name: "新窗口打开 PDF", exact: true })).toHaveAttribute("href", "/api/v2/artifacts/pdf1");
  await expect(page.getByRole("link", { name: "新窗口打开 PDF", exact: true })).toHaveAttribute("target", "_blank");
  await expect(page.getByText("沙箱未启用，当前仅显示历史 PDF", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "编译 PDF", exact: true })).toHaveCount(0);
});
