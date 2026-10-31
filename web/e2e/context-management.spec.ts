import { expect, test, type Page } from "@playwright/test";
import type { ContextStatus } from "../lib/types";

const date = "2026-10-29T08:00:00Z";
async function setup(page: Page, options: { enabled?: boolean; paused?: boolean } = {}) {
  const status: ContextStatus = { enabled: options.enabled ?? true, budget: { input_tokens: 36000, budget_tokens: 64000, estimated: true }, last_result: { status: "skipped", reason: "cooldown" }, coverage: { complete: false, indexed: 4, total: 5, degraded: true }, summary: { version: 1, sources: [{ reference: "history:source-1", message_id: "m1" }] }, branches: [{ id: "branch1", title: "临时讨论天气", status: "excluded", message_ids: ["b1", "b2"] }], events: [{ id: 1, run_id: "compact-old", seq: 1, type: "context.committed", event_key: null, parent_id: null, status: "completed", payload: { version: 1 }, created_at: date }] };
  const state = { status, compacts: [] as Record<string, unknown>[], restores: [] as Record<string, unknown>[], resumes: [] as Record<string, unknown>[], reads: [] as string[], wrongRequests: [] as string[], failCompact: false, paused: options.paused ?? false };
  const run = () => ({ id: "r1", thread_id: "t1", status: state.paused ? "waiting_for_input" : "completed", done: !state.paused, delivered: !state.paused, delivery_status: "delivered", state: state.paused ? { interrupt: { type: "context_recovery", reason: "输入超过可用预算" } } : {}, input: {}, output: { summary: "已完成研究分析" }, error: null, updated_at: date });
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    let json: unknown = [];
    if (path.endsWith("/auth/me")) json = { id: "u1", username: "context-tester" };
    if (path === "/api/v2/threads") json = [{ id: "t1", title: "上下文回归", project_id: "p1", metadata: {}, updated_at: date }];
    if (path === "/api/v2/workspaces") json = [{ id: "p1", name: "研究项目" }];
    if (path.endsWith("/messages")) { if (method !== "GET") state.wrongRequests.push(path); json = { messages: [{ id: "m1", role: "human", content: "分析论文实验", metadata: { run_id: "r1" } }, { id: "m2", role: "assistant", content: "已完成研究分析", metadata: { run_id: "r1" }, answer: { summary: "已完成研究分析" } }], checkpoint_id: "cp1", next_cursor: null }; }
    if (path.endsWith("/state")) json = { checkpoint_id: "cp1", active_run: state.paused ? run() : null, delivery: state.paused ? [] : [run()], queue: [], interrupts: state.paused ? [{ id: "int1", value: { type: "context_recovery", reason: "输入超过可用预算" } }] : [] };
    if (path.endsWith("/context")) json = state.status;
    if (path.endsWith("/context/compact")) {
      state.compacts.push(request.postDataJSON());
      if (state.failCompact) { await route.fulfill({ status: 503, json: { detail: "队列暂不可用" } }); return; }
      json = { ...run(), id: "compact1", kind: "context", status: "queued", done: false, delivered: false, input: {} };
    }
    if (path.endsWith("/context/branches/branch1/restore")) { state.restores.push(request.postDataJSON()); state.status.branches![0].status = "restored"; json = state.status; }
    if (path.endsWith("/context/read")) { state.reads.push(url.search); json = { reference: "history:source-1", content: url.searchParams.get("cursor") ? "第二页：学习率 0.001。" : "第一页：用户原话。", next_cursor: url.searchParams.get("cursor") ? null : "page2", source_time: date, sha256: "a".repeat(64) }; }
    if (path.endsWith("/runs/r1/resume")) { state.resumes.push(request.postDataJSON()); state.paused = false; json = run(); }
    if (path.endsWith("/runs/r1")) json = run();
    if (path.endsWith("/events")) json = [];
    if (path.endsWith("/retry") || path.endsWith("/runs") && method === "POST") state.wrongRequests.push(path);
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ json });
  });
  await page.goto("/chat?thread_id=t1");
  await expect(page.getByRole("heading", { name: "上下文回归", exact: true })).toBeVisible();
  return state;
}

test("disabled capability leaves the chat without context controls", async ({ page }) => {
  const state = await setup(page, { enabled: false });
  await expect(page.getByLabel("会话上下文", { exact: true })).toHaveCount(0);
  await expect(page.getByText("已完成研究分析", { exact: true })).toBeVisible();
  expect(state.compacts).toHaveLength(0);
});

test("persisted budget, coverage and context event survive reload", async ({ page }) => {
  await setup(page);
  const panel = page.getByLabel("会话上下文", { exact: true });
  await expect(panel).toContainText("36,000 / 64,000 tokens · 估算");
  await panel.locator("summary").first().click();
  await expect(panel).toContainText("历史索引覆盖 4 / 5 条 · 覆盖不足 · 语义检索降级");
  await expect(panel).toContainText("仍在整理间隔内");
  await expect(panel.getByText("上下文摘要已保存", { exact: true })).toBeVisible();
  await page.reload();
  await panel.locator("summary").first().click();
  await expect(panel.getByText("上下文摘要已保存", { exact: true })).toHaveCount(1);
});

test("manual compaction reuses the idempotency key after a queue failure and adds no user message", async ({ page }) => {
  const state = await setup(page); state.failCompact = true;
  const panel = page.getByLabel("会话上下文", { exact: true });
  await panel.locator("summary").first().click();
  await panel.getByRole("button", { name: "整理上下文", exact: true }).click();
  await expect(panel.getByRole("alert")).toHaveText("队列暂不可用");
  state.failCompact = false;
  await panel.getByRole("button", { name: "整理上下文", exact: true }).click();
  await expect.poll(() => state.compacts.length).toBe(2);
  expect(state.compacts[0].idempotency_key).toBeTruthy();
  expect(state.compacts[0]).toEqual(state.compacts[1]);
  expect(state.wrongRequests).toEqual([]);
});

test("context recovery resumes the same run with the durable interruption binding", async ({ page }) => {
  const state = await setup(page, { paused: true });
  await page.getByRole("button", { name: "重试上下文整理", exact: true }).click();
  await expect.poll(() => state.resumes.length).toBe(1);
  expect(state.resumes[0]).toEqual({ type: "context_recovery", interrupt_id: "int1", checkpoint_id: "cp1" });
  expect(state.compacts).toEqual([]); expect(state.wrongRequests).toEqual([]);
});

test("paused run blocks a new compaction request", async ({ page }) => {
  await setup(page, { paused: true });
  const panel = page.getByLabel("会话上下文", { exact: true });
  await panel.locator("summary").first().click();
  await expect(panel.getByRole("button", { name: "整理上下文", exact: true })).toBeDisabled();
});

test("source reads retain stable reference and paginate the original text", async ({ page }) => {
  const state = await setup(page);
  const panel = page.getByLabel("会话上下文", { exact: true });
  await panel.locator("summary").first().click();
  await panel.getByRole("button", { name: "查看原文 1", exact: true }).click();
  await expect(panel.getByLabel("上下文原文")).toContainText("第一页：用户原话。");
  await panel.getByRole("button", { name: "读取下一页原文", exact: true }).click();
  await expect(panel.getByLabel("上下文原文")).toContainText("第一页：用户原话。第二页：学习率 0.001。");
  expect(state.reads[1]).toContain("cursor=page2");
  expect(state.reads.every(query => query.includes("reference=history%3Asource-1"))).toBeTruthy();
});

test("excluded branch can be restored and stays restored after refresh", async ({ page }) => {
  const state = await setup(page);
  const panel = page.getByLabel("会话上下文", { exact: true });
  await panel.locator("summary").first().click();
  await panel.getByRole("button", { name: "重新纳入主任务上下文", exact: true }).click();
  await expect(panel.getByLabel("临时支线")).toContainText("临时讨论天气 · 已纳入");
  expect(state.restores[0].idempotency_key).toBeTruthy();
  await page.reload(); await panel.locator("summary").first().click();
  await expect(panel.getByRole("button", { name: "重新纳入主任务上下文", exact: true })).toHaveCount(0);
});

test("unknown usage is shown as unknown rather than zero", async ({ page }) => {
  const state = await setup(page); state.status.budget = {};
  await page.reload();
  await expect(page.getByLabel("会话上下文", { exact: true })).toContainText("未知 / 未知 tokens · 计量待确认");
});

test("context controls and original text fit desktop, tablet and phone", async ({ page }, testInfo) => {
  await setup(page);
  const panel = page.getByLabel("会话上下文", { exact: true });
  await panel.locator("summary").first().click();
  await panel.getByRole("button", { name: "查看原文 1", exact: true }).click();
  await expect(panel.getByLabel("上下文原文")).toBeVisible();
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(panel.getByRole("button", { name: "整理上下文", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    await page.screenshot({ path: testInfo.outputPath(`context-${width}.png`) });
  }
});
