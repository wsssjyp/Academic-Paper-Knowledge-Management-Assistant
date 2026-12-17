import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge" });
const date = "2026-10-18T00:00:00Z";
const run = { id: "r1", thread_id: "t1", status: "waiting_approval", done: false, delivered: false, state: {}, input: {}, output: null, error: null };
const authorization = { type: "workspace_authorization", task_type: "compile", target_path: "main.tex", project_id: "p1", operations: ["compile_and_export", "write_shared_files"], base_version_id: "version-private-details", skills: [] };
const question = { type: "information_request", questions: [{ question: "使用哪个入口文件？", suggestion: "main.tex" }, { question: "摘要用于什么场景？", suggestion: "先生成候选，审阅后接受" }] };

async function setup(page: Page, initial: object, runOverride: { status?: string; done?: boolean; delivered?: boolean; error?: string; state?: Record<string, unknown> } = {}) {
  const fixture = { interrupt: initial, interruptId: "int1", error: false, submitted: [] as Record<string, unknown>[], events: [] as object[] };
  await page.route("**/api/v2/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目" }];
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "研究", project_id: "p1", metadata: {}, updated_at: date }];
    if (path.endsWith("/messages")) body = { messages: [], next_cursor: null, checkpoint_id: "cp1" };
    if (path.endsWith("/state")) body = { checkpoint_id: "cp1", active_run: { ...run, ...runOverride, state: { ...runOverride.state, interrupt: fixture.interrupt } }, interrupts: [{ id: fixture.interruptId, value: fixture.interrupt }], queue: [], delivery: [] };
    if (path.endsWith("/runs/r1")) body = { ...run, ...runOverride, state: { ...runOverride.state, interrupt: fixture.interrupt } };
    if (path.endsWith("/tool-operations")) body = [{ id: "operation-1", tool_name: "paper_relation_create", status: "unknown", created_at: date }];
    if (path.endsWith("/resume")) {
      fixture.submitted.push(route.request().postDataJSON());
      if (fixture.error) { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "请刷新后重试" }) }); return; }
      // Deliberately return stale interrupts in all later state polls.
      body = { ...run, status: "running" };
    }
    if (path.endsWith("/events")) body = fixture.events;
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  return fixture;
}

test("authorization is concise, retains shared-write scope, and stays dismissed after stale polls", async ({ page }) => {
  const fixture = await setup(page, authorization); await page.goto("/chat");
  await expect(page.getByText("编译 main.tex", { exact: true })).toBeVisible();
  await expect(page.getByText("本次任务还允许写入共享文件。", { exact: true })).toBeVisible();
  await expect(page.getByText("基础版本：version-private-details", { exact: true })).not.toBeVisible();
  await page.getByRole("button", { name: "授权本次任务", exact: true }).click();
  await expect(page.getByRole("button", { name: "授权本次任务", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "刷新会话状态" }).click();
  await expect(page.getByRole("button", { name: "授权本次任务", exact: true })).toHaveCount(0);
  expect(fixture.submitted).toHaveLength(1); expect(fixture.submitted[0]).toMatchObject({ checkpoint_id: "cp1", interrupt_id: "int1", approved: true });
  // A genuinely new interrupt must still appear.
  fixture.interruptId = "int2";
  await page.getByRole("button", { name: "刷新会话状态" }).click();
  await expect(page.getByRole("button", { name: "授权本次任务", exact: true })).toBeVisible();
});

test("failed authorization keeps the card available for retry", async ({ page }) => {
  const fixture = await setup(page, authorization); fixture.error = true; await page.goto("/chat");
  await page.getByRole("button", { name: "授权本次任务", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "请刷新后重试" })).toBeVisible();
  await expect(page.getByRole("button", { name: "授权本次任务", exact: true })).toBeEnabled();
});

test("questions have separate suggestions and answers; selecting suggestions never auto-submits", async ({ page }) => {
  const fixture = await setup(page, question); await page.goto("/chat");
  const form = page.getByRole("form", { name: "补充信息" });
  await expect(form.getByRole("textbox")).toHaveCount(2);
  await form.getByRole("button", { name: "采用建议" }).first().click();
  expect(fixture.submitted).toHaveLength(0);
  await expect(form.getByRole("button", { name: "提交补充", exact: true })).toBeDisabled();
  await form.getByRole("textbox").nth(1).fill("用于正式论文摘要，先审阅候选");
  await form.getByRole("button", { name: "提交补充", exact: true }).click();
  await expect(form).toHaveCount(0);
  expect(fixture.submitted[0].information).toContain("回答：main.tex");
  expect(fixture.submitted[0].information).toContain("回答：用于正式论文摘要，先审阅候选");
  expect(fixture.submitted[0]).not.toHaveProperty("approved");
});

test("process shows public actions, actual calls and logs, PDF links, with deduplicated environment", async ({ page }) => {
  const fixture = await setup(page, question);
  const event = (seq: number, type: string, payload: object) => ({ id: seq, run_id: "r1", seq, type, payload, created_at: date });
  fixture.events = [event(1, "model.message", { content: "检查固定草稿并生成 PDF 供预览。", tool_calls: [{ id: "c1", name: "workspace_compile" }], reasoning_content: "PRIVATE_REASONING" }), event(2, "sandbox.preparing", {}), event(3, "sandbox.ready", { logical_id: "sandbox1", generation: 2 }), event(4, "tool.started", { tool_name: "workspace_compile", tool_call_id: "c1", arguments: { main_path: "main.tex" } }), event(5, "tool.finished", { tool_name: "workspace_compile", tool_call_id: "c1", status: "ok", duration_ms: 1000, output: { summary: "PDF 已生成。", compile: { exit_code: 0, output: "fontspec warning: CJK" }, artifacts: [{ artifact_id: "pdf1", name: "thesis-preview.pdf", media_type: "application/pdf" }] } })];
  await page.goto("/chat");
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline.getByText("检查固定草稿并生成 PDF 供预览。", { exact: true })).toBeVisible();
  await expect(timeline.getByText("执行环境已就绪", { exact: true })).toHaveCount(1);
  await expect(page.getByText("PRIVATE_REASONING")).toHaveCount(0);
  await expect(timeline.getByRole("link", { name: "在论文草稿中预览 PDF →" })).toHaveAttribute("href", "/draft?project_id=p1");
  await timeline.getByText("工具详情", { exact: true }).last().click();
  await timeline.getByText("执行日志", { exact: true }).click();
  await expect(timeline.getByText("fontspec warning: CJK", { exact: true })).toBeVisible();
  await page.screenshot({ path: "test-results/chat-process-and-questions.png", fullPage: true });
});

test("tool-call summary drafts are kept out of the final answer area", async ({ page }) => {
  const fixture = await setup(page, question);
  const identity = { message_id: "r1:answer", generation_id: "g1" };
  fixture.events = [
    { id: 1, run_id: "r1", seq: 1, type: "answer.started", payload: { ...identity, offset: 0 }, created_at: date },
    { id: 2, run_id: "r1", seq: 2, type: "answer.delta", payload: { ...identity, offset: 0, text: "正在调用编译工具的中间说明" }, created_at: date },
    { id: 3, run_id: "r1", seq: 3, type: "answer.aborted", payload: { ...identity, reason: "tool_call" }, created_at: date },
    { id: 4, run_id: "r1", seq: 4, type: "model.message", payload: { content: '{"summary":"正在调用编译工具的中间说明"}', tool_calls: [{ id: "c1", name: "workspace_compile" }] }, created_at: date },
  ];
  await page.goto("/chat");
  await expect(page.getByText("正在调用编译工具的中间说明", { exact: true })).toHaveCount(1);
  await expect(page.getByLabel("研究时间线").getByText("正在调用编译工具的中间说明", { exact: true })).toBeVisible();
  await expect(page.getByText("回答未完成", { exact: true })).toHaveCount(0);
});


test("unknown write offers only a read-only status check and survives reload", async ({ page }) => {
  await setup(page, {}, { status: "failed", error: "Execution outcome needs reconciliation", state: { error_detail: { version: 1, code: "unknown_result", category: "unknown_outcome", next_action: "reconcile", retryable: false } } });
  const writes: string[] = [];
  page.on("request", request => { if (request.method() === "POST" && /\/runs(?:\/|$)/.test(new URL(request.url()).pathname)) writes.push(request.url()); });
  await page.goto("/chat");
  await expect(page.getByRole("button", { name: "重试", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "核对操作状态", exact: true }).click();
  await expect(page.getByLabel("操作核对结果")).toContainText("operation-1");
  await expect(page.getByLabel("操作核对结果")).toContainText("执行结果待核对");
  expect(writes).toHaveLength(0);
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByRole("button", { name: "核对操作状态", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `../.taste-skill/tool-reliability/reconcile-${width}.png`, fullPage: true });
  }
  await page.reload();
  await expect(page.getByRole("button", { name: "核对操作状态", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "重试", exact: true })).toHaveCount(0);
});

test("budget stop is explicit and survives reload without submitting another run", async ({ page }) => {
  const message = "任务已达到Token预算上限（max_tokens），本次任务已停止。";
  await setup(page, {}, { status: "failed", error: message, state: { error_detail: {
    version: 1, code: "tokens_budget_exhausted", message, category: "business", next_action: "stop",
    retryable: false, budget: { dimension: "tokens", limit: 20000, used: 20496 },
  } } });
  const writes: string[] = [];
  page.on("request", request => { if (request.method() === "POST" && /\/runs(?:\/|$)/.test(new URL(request.url()).pathname)) writes.push(request.url()); });
  await page.goto("/chat");
  await expect(page.getByRole("status").filter({ hasText: "max_tokens" })).toContainText("本次任务已停止");
  await expect(page.getByLabel("任务预算")).toContainText("继续前需明确提高上限");
  await expect(page.getByRole("button", { name: "提高上限并继续" })).toBeDisabled();
  await page.reload();
  await expect(page.getByRole("status").filter({ hasText: "max_tokens" })).toBeVisible();
  expect(writes).toHaveLength(0);
});

test("timeline restores structured argument correction and retry labels", async ({ page }) => {
  const fixture = await setup(page, {});
  fixture.events = [
    { id: 1, run_id: "r1", seq: 1, type: "tool.finished", payload: { tool_name: "paper_search", tool_call_id: "invalid", status: "error", error_detail: { code: "invalid_arguments", next_action: "correct_arguments" } }, created_at: date },
    { id: 2, run_id: "r1", seq: 2, type: "tool.retry", payload: { tool_name: "search_chunks", tool_call_id: "retry", status: "retrying", attempt: 2, error_detail: { next_action: "wait" } }, created_at: date },
  ];
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线").getByText("参数待修正", { exact: true })).toBeVisible();
  await expect(page.getByLabel("研究时间线").getByText("正在重试 · 第 2 次尝试", { exact: true })).toBeVisible();
});
