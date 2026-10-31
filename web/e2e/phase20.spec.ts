import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE20_BROWSER_CHANNEL });

const project = { id: "p1", name: "固定实验项目", current_version_id: "v1", template_version: "generic", created_at: "2026-10-12T10:00:00Z" };
const thread = { id: "t1", title: "项目会话", project_id: "p1", graph_version: "phase20-v1", user_id: "u1", metadata: {}, created_at: project.created_at, updated_at: project.created_at };
const run = { id: "r1", thread_id: "t1", user_id: "u1", status: "queued", mode: "normal", kind: "async", done: false, delivered: false, delivery_status: "pending", artifact_id: null, parent_run_id: null, input: { goal: "新的研究问题" }, output: null, state: {}, error: null, queue_sequence: 1, created_at: project.created_at, updated_at: project.created_at, done_at: null, delivered_at: null };
const note = { path: "/memories/projects/p1/achievement.md", project_id: "p1", revision: 1, content: "## 研究目标\n\n服务器原始笔记", content_hash: "hash", sources: { kind: "initialize" }, sync_status: "synced", update_jobs: [] };

async function common(page: Page) {
  await page.route("**/api/v2/**", async (route) => {
    const url = new URL(route.request().url()), path = url.pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user", display_name: "用户" };
    if (path === "/api/v2/workspaces") body = [project];
    if (path.endsWith("/workspaces/p1/files")) body = [{ path: "main.tex", content: "正式正文", version_id: "v1" }];
    if (path.endsWith("/workspaces/p1/versions")) body = [{ id: "v1", reason: "manual_edit", created_at: project.created_at, missing_facts: [], source_ids: [] }];
    if (path === "/api/v2/threads") body = [thread];
    if (/\/threads\/[^/]+\/messages$/.test(path)) body = { messages: [], checkpoint_id: "cp1", next_cursor: null };
    if (/\/threads\/[^/]+\/state$/.test(path)) body = { thread_id: path.split("/").at(-2), project_id: "p1", checkpoint_id: "cp1", active_run: null, queue: [], interrupts: [], tasks: [], subagents: [], delivery: [] };
    if (path === "/api/v2/memory/achievement") body = note;
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
}

test("fixed project research retries use same key and queued input stays separate", async ({ page }) => {
  await common(page);
  const payloads: Array<Record<string, unknown>> = [];
  let queued = false, prepareCalls = 0;
  page.on("request", (request) => { if (request.url().includes("/prepare")) prepareCalls++; });
  await page.route("**/api/v2/threads/t1/runs", async (route) => {
    payloads.push(route.request().postDataJSON());
    if (payloads.length === 1) { await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "队列暂不可用，请重试" }) }); return; }
    queued = true;
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(run) });
  });
  await page.route("**/api/v2/threads/t1/state", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ thread_id: "t1", project_id: "p1", checkpoint_id: "cp1", active_run: null, queue: queued ? [run] : [], interrupts: [], tasks: [], subagents: [], delivery: [] }) }));
  await page.goto("/chat");
  await expect(page.getByRole("region", { name: "研究对话", exact: true })).toContainText("固定实验项目");
  await page.getByPlaceholder("研究目标").fill("新的研究问题");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.getByText("队列暂不可用，请重试")).toBeVisible();
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.getByRole("region", { name: "排队请求" })).toContainText("新的研究问题");
  expect(payloads[0].idempotency_key).toBe(payloads[1].idempotency_key);
  expect(payloads[1].project_id).toBe("p1");
  expect(payloads[1].task_type).toBeUndefined();
  expect(prepareCalls).toBe(0);
  await expect(page.getByText("新建绑定论文项目的会话后提交研究任务")).toBeVisible();
});

test("work notes keep dirty buffer and original revision through background refresh and 409", async ({ page }) => {
  await common(page);
  let newer = false;
  let saved: Record<string, unknown> | null = null;
  await page.route("**/api/v2/memory/achievement**", async (route) => {
    if (route.request().method() === "PUT") { saved = route.request().postDataJSON(); await route.fulfill({ status: 409, contentType: "application/json", body: '{"detail":"Base revision has changed"}' }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(newer ? { ...note, revision: 2, content: "服务器新笔记" } : note) });
  });
  await page.goto("/draft");
  await page.getByLabel("论文项目").selectOption("p1");
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue(/服务器原始笔记/);
  await page.getByLabel("项目工作笔记内容").fill("人工未保存的思路");
  newer = true;
  await page.getByRole("button", { name: "刷新同步状态", exact: true }).click();
  await expect(page.getByText("服务器已有更新", { exact: false })).toBeVisible();
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue("人工未保存的思路");
  await page.getByRole("button", { name: "保存工作笔记", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Base revision has changed" })).toBeVisible();
  expect((saved as Record<string, unknown> | null)?.base_revision).toBe(1);
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue("人工未保存的思路");
});

test("failed note retry does not rerun writing or replace unsaved edits", async ({ page }) => {
  await common(page);
  let retryCount = 0, writingCount = 0;
  const failed = { ...note, sync_status: "failed", update_jobs: [{ id: "j1", status: "failed", source_event_id: "workspace:event1", sources: { candidate_id: "c1" }, attempts: 5, error: "Store不可用" }] };
  await page.route("**/api/v2/memory/achievement?**", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify(failed) }));
  await page.route("**/api/v2/memory/update-jobs/j1/retry", async (route) => { retryCount++; await route.fulfill({ contentType: "application/json", body: '{"id":"j1","status":"pending"}' }); });
  page.on("request", (request) => { if (request.method() === "POST" && /\/runs(?:\?|$)/.test(request.url())) writingCount++; });
  await page.goto("/draft");
  await page.getByLabel("论文项目").selectOption("p1");
  await expect(page.getByText("工作笔记尚未同步，已生成的候选稿仍可审阅。")).toBeVisible();
  await page.getByLabel("项目工作笔记内容").fill("继续编辑的人工笔记");
  await page.getByRole("button", { name: "仅重试笔记同步", exact: true }).click();
  await expect.poll(() => retryCount).toBe(1);
  expect(writingCount).toBe(0);
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue("继续编辑的人工笔记");
});

test("new conversation sends the selected project and fixes its workspace scope", async ({ page }) => {
  await common(page);
  let payload: Record<string, unknown> | null = null;
  await page.route("**/api/v2/threads", async (route) => {
    if (route.request().method() === "POST") { payload = route.request().postDataJSON(); await route.fulfill({ status: 201, contentType: "application/json", body: JSON.stringify({ ...thread, id: "t2", title: "研究任务" }) }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify([thread]) });
  });
  await page.goto("/chat");
  await page.getByLabel("新会话项目").selectOption("p1");
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await expect.poll(() => (payload as Record<string, unknown> | null)?.project_id).toBe("p1");
  await expect(page.getByRole("region", { name: "研究对话", exact: true })).toContainText("固定实验项目");
});

test("history snapshot pagination and interrupt resume carry stable server identity", async ({ page }) => {
  await common(page);
  const interrupted = { ...run, status: "interrupted", state: { interrupt: { type: "information_request", question: "补充数据集" } } };
  const calls: string[] = [];
  let resume: Record<string, unknown> | null = null;
  await page.route("**/api/v2/threads/t1/messages**", async (route) => {
    const cursor = new URL(route.request().url()).searchParams.get("cursor");
    calls.push(cursor ?? "first");
    const message = { id: cursor ? "m2" : "m1", thread_id: "t1", role: cursor ? "tool" : "assistant", name: "paper_search", content: cursor ? "查到论文" : [{ type: "text", text: "正在检索" }], metadata: {}, tool_calls: cursor ? [] : [{ id: "tc1", name: "paper_search", args: { query: "实验" } }] };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ messages: [message], checkpoint_id: "cp1", next_cursor: cursor ? null : "fixed-cursor" }) });
  });
  await page.route("**/api/v2/threads/t1/state", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ thread_id: "t1", project_id: "p1", checkpoint_id: "cp1", active_run: interrupted, queue: [], delivery: [], interrupts: [{ id: "int1", value: { type: "information_request", question: "补充数据集" } }], tasks: [], subagents: [] }) }));
  await page.route("**/api/v2/runs/r1", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify(interrupted) }));
  await page.route("**/api/v2/runs/r1/resume", async (route) => { resume = route.request().postDataJSON(); await route.fulfill({ contentType: "application/json", body: JSON.stringify({ ...run, status: "running" }) }); });
  await page.goto("/chat");
  await expect(page.getByText("研究过程与工具进度", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "加载更多历史（固定快照）" }).click();
  await page.getByText("研究过程与工具进度", { exact: true }).click();
  await expect(page.getByText("研究工具已返回结果", { exact: true })).toBeVisible();
  expect(calls).toContain("fixed-cursor");
  await page.getByPlaceholder("补充信息").fill("使用公开数据集");
  await page.getByRole("button", { name: "提交补充", exact: true }).click();
  await expect.poll(() => (resume as Record<string, unknown> | null)?.interrupt_id).toBe("int1");
  expect((resume as Record<string, unknown> | null)?.checkpoint_id).toBe("cp1");
});

test("draft save locks the edit buffer until the version transaction finishes", async ({ page }) => {
  await common(page);
  let finish: (() => void) | undefined;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  await page.route("**/api/v2/workspaces/p1/files", async (route) => {
    if (route.request().method() === "PUT") {
      await pending;
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ id: "v2" }) });
    } else await route.fulfill({ contentType: "application/json", body: JSON.stringify([{ path: "main.tex", content: "正式正文", version_id: "v1" }]) });
  });
  await page.goto("/draft");
  await page.getByLabel("论文项目").selectOption("p1");
  await expect(page.getByLabel("章节文件内容")).toHaveValue("正式正文");
  await page.getByLabel("章节文件内容").fill("本次手工修改");
  await page.getByRole("button", { name: "保存新版本", exact: true }).click();
  await expect(page.getByLabel("章节文件内容")).toBeDisabled();
  await expect(page.getByLabel("目标文件")).toBeDisabled();
  finish?.();
  await expect(page.getByLabel("章节文件内容")).toBeEnabled();
});
