import { expect, test, type Page } from "@playwright/test";
import { timelineEntries } from "../components/ResearchTimeline";
import type { RunEvent } from "../lib/types";

const date = "2026-10-30T08:00:00Z";
const decision = { revision: 1, task_kind: "mixed", required_roles: ["researcher", "writer"], tasks: [{ id: "search", intent: "retrieve_sources", slots: { query: "PRIVATE_ROUTER_SLOT" }, depends_on: [] }, { id: "write", intent: "draft_text", slots: {}, depends_on: ["search"] }], message: "先查找论文，再撰写相关工作。" };
const event = (seq: number, type: string, payload: Record<string, unknown>): RunEvent => ({ id: seq, run_id: "r1", seq, type, payload, event_key: null, parent_id: null, status: null, created_at: date });

async function setup(page: Page, options: { paused?: "intent_recovery" | "information_request"; events?: RunEvent[] } = {}) {
  const state = { paused: options.paused, resumes: [] as Record<string, unknown>[], wrongRequests: [] as string[] };
  const interrupt = () => state.paused === "intent_recovery" ? { type: "intent_recovery", run_id: "r1", reason: "PRIVATE_PROVIDER_ERROR", message: "意图识别服务暂时失败，请重试识别。" } : { type: "information_request", run_id: "r1", questions: [{ question: "请明确需要修改的目标文件。", suggestion: "选择一个项目文件。" }] };
  const run = () => ({ id: "r1", thread_id: "t1", status: state.paused ? "waiting_for_input" : "completed", done: !state.paused, delivered: !state.paused, delivery_status: "delivered", state: state.paused ? { interrupt: interrupt(), interrupt_id: "int1" } : {}, input: { goal: "查找论文，再写相关工作" }, output: { summary: "相关工作已准备" }, error: null, updated_at: date });
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    let json: unknown = [];
    if (path.endsWith("/auth/me")) json = { id: "u1", username: "intent-tester" };
    if (path === "/api/v2/threads") json = [{ id: "t1", title: "意图识别回归", project_id: "p1", metadata: {}, updated_at: date }];
    if (path === "/api/v2/workspaces") json = [{ id: "p1", name: "时间序列异常检测" }];
    if (path.endsWith("/context")) json = { enabled: false };
    if (path.endsWith("/messages")) json = { messages: [{ id: "m1", role: "human", content: "查找论文，再写相关工作", metadata: { run_id: "r1" } }, ...(!state.paused ? [{ id: "m2", role: "assistant", content: "相关工作已准备", metadata: { run_id: "r1" } }] : [])], checkpoint_id: "cp1", next_cursor: null };
    if (path.endsWith("/state")) json = { checkpoint_id: "cp1", active_run: state.paused ? run() : null, delivery: state.paused ? [] : [run()], queue: [], interrupts: state.paused ? [{ id: "int1", value: interrupt() }] : [] };
    if (path.endsWith("/runs/r1/resume")) { state.resumes.push(request.postDataJSON()); state.paused = undefined; json = run(); }
    if (path.endsWith("/runs/r1")) json = run();
    if (path.endsWith("/events")) json = options.events ?? [];
    if (path.endsWith("/retry") || path.endsWith("/runs") && request.method() === "POST" || path.endsWith("/messages") && request.method() !== "GET") state.wrongRequests.push(path);
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: (options.events ?? []).map((item) => `id: ${item.seq}\nevent: ${item.type}\ndata: ${JSON.stringify(item)}\n\n`).join("") + ": heartbeat\n\n" }); return; }
    await route.fulfill({ json });
  });
  await page.goto("/chat?thread_id=t1");
  await expect(page.getByRole("heading", { name: "意图识别回归", exact: true })).toBeVisible();
  return state;
}

test("intent events reconcile by run and revision without retaining raw router data", () => {
  const events = [event(1, "intent.recognized", decision), event(2, "intent.recognized", { ...decision, raw_input: "PRIVATE_INPUT", validation_error: "PRIVATE_ERROR" })];
  const entries = timelineEntries(events);
  expect(entries).toHaveLength(1);
  expect(entries[0].intent?.actions).toEqual(["资料检索", "论文写作"]);
  expect(JSON.stringify(entries)).not.toContain("PRIVATE_");
  expect(timelineEntries([...events, { ...events[1], run_id: "r2" }, event(3, "intent.recognized", { ...decision, revision: 2 })])).toHaveLength(3);
});

test("recognized actions and roles survive duplicate events and refresh", async ({ page }) => {
  await setup(page, { events: [event(1, "intent.recognized", decision), event(2, "intent.recognized", decision)] });
  for (let load = 0; load < 2; load++) {
    const timeline = page.getByLabel("研究时间线");
    await expect(timeline.getByText("任务意图已识别", { exact: true })).toHaveCount(1);
    await expect(timeline.getByLabel("任务意图")).toContainText("资料检索 → 论文写作");
    await expect(timeline.getByLabel("任务意图")).toContainText("资料 Agent、写作 Agent");
    await expect(timeline).not.toContainText("PRIVATE_");
    await expect(timeline.getByText("工具详情", { exact: true })).toHaveCount(0);
    if (load === 0) await page.reload();
  }
});

test("router service failure resumes the same run with the durable interruption binding", async ({ page }, testInfo) => {
  const state = await setup(page, { paused: "intent_recovery", events: [event(1, "intent.failed", { revision: 1, reason: "PRIVATE_PROVIDER_ERROR", raw_response: "PRIVATE_OUTPUT" })] });
  await expect(page.getByLabel("意图识别暂停")).toContainText("意图识别服务暂时失败，请重试识别。");
  await expect(page.getByLabel("研究时间线").getByText("意图识别暂时失败", { exact: true })).toHaveCount(1);
  await expect(page.getByLabel("消息记录")).not.toContainText("PRIVATE_");
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByLabel("意图识别暂停").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "重试识别", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    await page.screenshot({ path: testInfo.outputPath(`intent-recovery-${width}.png`), fullPage: true });
  }
  await page.reload();
  await expect(page.getByLabel("研究时间线").getByText("意图识别暂时失败", { exact: true })).toHaveCount(1);
  await page.getByRole("button", { name: "重试识别", exact: true }).click();
  await expect.poll(() => state.resumes.length).toBe(1);
  expect(state.resumes[0]).toEqual({ type: "intent_recovery", interrupt_id: "int1", checkpoint_id: "cp1" });
  await expect(page.getByLabel("意图识别暂停")).toHaveCount(0);
  expect(state.wrongRequests).toEqual([]);
});

test("missing target remains an information request rather than a system retry", async ({ page }) => {
  await setup(page, { paused: "information_request", events: [event(1, "intent.clarification_required", { revision: 1, task_kind: "writing", required_roles: ["writer"], tasks: [{ intent: "revise_text" }], missing_slots: ["target_path"], questions: [{ question: "请明确需要修改的目标文件。" }] })] });
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline).toContainText("任务信息待补充");
  await expect(timeline.getByLabel("任务意图")).toContainText("目标文件");
  await expect(page.getByRole("button", { name: "重试识别", exact: true })).toHaveCount(0);
  await expect(page.getByText("请明确需要修改的目标文件。", { exact: true })).toHaveCount(2);
});
