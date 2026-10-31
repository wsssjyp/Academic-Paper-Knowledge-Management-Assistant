import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE25_BROWSER_CHANNEL ?? "msedge" });
const date = "2026-10-18T00:00:00Z";
const event = (seq: number, type: string, payload: object, run_id = "r1") => ({ id: seq, run_id, seq, type, payload, status: null, event_key: null, parent_id: null, created_at: date });

async function setup(page: Page, initial: ReturnType<typeof event>[]) {
  const fixture = { events: initial, submissions: [] as Record<string, unknown>[] };
  const run = { id: "r1", thread_id: "t1", status: "succeeded", done: true, delivered: true, state: {}, input: {}, output: null, error: null };
  await page.route("**/api/v2/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "角色协作", project_id: "p1", metadata: {}, updated_at: date }];
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "研究项目" }];
    if (path.endsWith("/messages")) body = { checkpoint_id: "cp1", next_cursor: null, messages: [{ id: "m1", role: "assistant", content: "任务汇总。", metadata: { run_id: "r1" } }] };
    if (path.endsWith("/state")) body = { active_run: null, delivery: [run], queue: [], interrupts: [] };
    if (path.endsWith("/runs/r1")) body = run;
    if (path.endsWith("/runs") && route.request().method() === "POST") { fixture.submissions.push(route.request().postDataJSON()); body = run; }
    if (path.endsWith("/events")) body = fixture.events;
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ json: body });
  });
  return fixture;
}

test("role tasks deduplicate updates, retain attribution and hide intermediate content", async ({ page }) => {
  const task = { subtask_id: "research-1", role: "researcher", goal: "整理基线证据", skill_versions: [{ name: "paper-evidence", version: "1", sha256: "abc" }] };
  const completed = event(5, "subtask.updated", { ...task, status: "succeeded", result: { handoff: { summary: "PRIVATE_SUMMARY", deliverables: [{ title: "证据清单", path: "/outputs/research/evidence.json", content: "PRIVATE_CANDIDATE" }] } }, review: { status: "accepted", reason: "来源和页码已核对", round: 1 } });
  const fixture = await setup(page, [event(1, "subtask.updated", { ...task, status: "queued" }), event(2, "subtask.updated", { ...task, status: "running" }), event(3, "subtask.updated", { subtask_id: "writer-1", role: "writer", goal: "撰写相关工作", status: "running" }), event(4, "tool.finished", { subtask_id: "research-1", role: "researcher", tool_call_id: "call1", tool_name: "paper_search", status: "ok", result_count: 2, output: { summary: "PRIVATE_TOOL_TEXT", output: "PRIVATE_LOG" } }), completed, completed, event(6, "model.message", { subtask_id: "research-1", role: "researcher", content: "PRIVATE_CHILD_MESSAGE", reasoning_content: "PRIVATE_REASONING", tool_calls: [{ id: "child-call" }] })]);
  await page.goto("/chat");
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline.locator('[data-subtask-id="research-1"]')).toHaveCount(1);
  await expect(timeline.locator('[data-subtask-id="writer-1"]')).toHaveCount(1);
  await expect(timeline.getByText("资料 Agent · 已完成", { exact: true })).toBeVisible();
  await expect(timeline.getByText("写作 Agent · 正在执行", { exact: true })).toBeVisible();
  await expect(timeline).toContainText("目标：整理基线证据");
  await expect(timeline).toContainText("审核通过 · 第 1 轮：来源和页码已核对");
  await expect(timeline).toContainText("paper-evidence@1");
  await expect(timeline).toContainText("归属：资料 Agent · research-1");
  await expect(timeline.getByLabel("子任务交付物")).toContainText("/outputs/research/evidence.json");
  await expect(timeline.locator('a[href*="evidence.json"]')).toHaveCount(0);
  await timeline.getByText("工具详情", { exact: true }).click();
  await expect(timeline).not.toContainText("PRIVATE_");
  await page.reload();
  await expect(page.getByLabel("研究时间线").locator('[data-subtask-id="research-1"]')).toHaveCount(1);
  await expect(page.getByRole("checkbox", { name: "外部检索", exact: true })).toHaveCount(0);
  await expect(page.getByText("仅检索论文库与项目材料", { exact: true })).toBeVisible();
  await page.getByLabel("研究消息", { exact: true }).fill("总结内部论文证据");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => fixture.submissions.length).toBe(1);
  expect(fixture.submissions[0]).toMatchObject({ research_options: { allow_external_search: false } });
});

test("latest review and execution states replace prior task state", async ({ page }) => {
  const task = { subtask_id: "experiment-1", role: "experimenter", goal: "设计消融实验" };
  const fixture = await setup(page, [event(1, "subtask.updated", { ...task, status: "running", review: { status: "pending", reason: "", round: 0 } })]);
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线")).toContainText("待审核 · 第 0 轮");
  fixture.events.push(event(2, "subtask.updated", { ...task, status: "succeeded", review: { status: "revision_requested", reason: "补充对照组", round: 1 } }));
  await page.reload();
  await expect(page.getByLabel("研究时间线")).toContainText("退回修改 · 第 1 轮：补充对照组");
  fixture.events.push(event(3, "subtask.updated", { subtask_id: "experiment-1", status: "unknown", review: { status: "blocked", reason: "等待原始数据", round: 2 } }));
  await page.reload();
  const card = page.getByLabel("研究时间线").locator('[data-subtask-id="experiment-1"]');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText("实验 Agent · 结果未知，等待核对");
  await expect(card).toContainText("目标：设计消融实验");
  await expect(card).toContainText("审核阻塞 · 第 2 轮：等待原始数据");
  await expect(card).not.toContainText("待审核");
  await expect(card).not.toContainText("补充对照组");
});

test("legacy events without roles and separate legacy calls remain readable", async ({ page }) => {
  await setup(page, [event(1, "subtask.updated", { id: "legacy-task", status: "running" }), event(2, "subtask.updated", { id: "legacy-task", status: "failed" }), event(3, "tool.finished", { tool_name: "paper_search", status: "ok", result_count: 1 }), event(4, "tool.finished", { tool_name: "paper_search", status: "ok", result_count: 1 }), event(5, "subtask.updated", { subtask_id: "legacy-2", status: "cancelled" }), event(6, "subtask.updated", { subtask_id: "legacy-timeout", status: "timed_out" }), event(7, "subtask.updated", { subtask_id: "role-timeout", role: "researcher", status: "timed_out" })]);
  await page.goto("/chat");
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline.locator('[data-subtask-id="legacy-task"]')).toHaveCount(1);
  await expect(timeline.getByText("子 Agent · 失败", { exact: true })).toBeVisible();
  await expect(timeline.getByText("子 Agent · 已取消", { exact: true })).toBeVisible();
  await expect(timeline.getByText("子 Agent · 已超时", { exact: true })).toBeVisible();
  await expect(timeline.getByText("资料 Agent · 已超时", { exact: true })).toBeVisible();
  await expect(timeline.getByText("找到 1 篇相关论文", { exact: true })).toHaveCount(2);
});
