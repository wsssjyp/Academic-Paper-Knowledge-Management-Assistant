import { expect, test, type Page } from "@playwright/test";
import type { Message, RunEvent } from "../lib/types";
import { researchProcessGroups } from "../lib/research-process";

const date = "2026-10-27T08:00:00Z";
const plan = { goal: "梳理跨模态检索的研究问题、约束与证据缺口", task_kind: "research", required_roles: ["researcher"] };
const event = (seq: number, type: string, payload: Record<string, unknown>, run_id = "r1"): RunEvent => ({ id: seq, run_id, seq, type, payload, status: null, parent_id: null, event_key: null, created_at: date });
const message = (id: string, role: string, content: string, extra: Partial<Message> = {}): Message => ({ id, role, content, thread_id: "t1", metadata: {}, created_at: date, ...extra });
const checkpoint = (id = "1", run = "r1") => [
  message(`user${id}`, "user", "请整理我的研究问题"),
  message(`call${id}`, "assistant", "先整理目标和约束，再确认需要补充的研究证据。", { tool_calls: [{ id: `c${id}`, name: "plan_research_task", args: plan }] }),
  message(`result${id}`, "tool", JSON.stringify({ plan }), { tool_call_id: `c${id}` }),
  message(`answer${id}`, "assistant", "已整理研究目标，可以继续检索与验证。", { metadata: run ? { run_id: run } : {} }),
];

async function setup(page: Page, messages: Message[], events: RunEvent[], active = false) {
  await page.route("**/api/v2/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    const run = { id: "r1", thread_id: "t1", status: active ? "running" : "completed", done: !active, delivered: !active, state: {}, input: {}, output: null, error: null };
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "researcher", display_name: "研究者" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "跨模态检索研究" }];
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "研究问题与证据梳理", project_id: "p1", metadata: {}, updated_at: date }];
    if (path.endsWith("/messages")) body = { messages, checkpoint_id: "cp1", next_cursor: null };
    if (path.endsWith("/state")) body = { active_run: active ? run : null, queue: [], delivery: [], interrupts: [] };
    if (path.endsWith("/runs/r1")) body = run;
    if (path.endsWith("/events")) body = events;
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ json: body });
  });
}

test("mixed checkpoint metadata merges into one detailed process before and after refresh", async ({ page }) => {
  await setup(page, checkpoint(), [event(1, "tool.finished", { tool_name: "plan_research_task", tool_call_id: "c1", status: "ok", duration_ms: 0 })]);
  await page.goto("/chat");
  for (let load = 0; load < 2; load++) {
    const timeline = page.getByLabel("研究时间线");
    await expect(timeline).toHaveCount(1);
    await expect(timeline.locator("ol > li").first()).toContainText("行动说明");
    await expect(timeline.getByText("研究任务规划完成", { exact: true })).toBeVisible();
    await expect(timeline.getByLabel("研究任务规划")).toContainText(plan.goal);
    await expect(timeline.getByLabel("研究任务规划")).toContainText("资料研究");
    await expect(timeline.getByLabel("研究任务规划")).toContainText("资料 Agent");
    await expect(timeline).not.toContainText("论文库检索完成");
    await expect(timeline).toContainText("小于 1 毫秒");
    await timeline.getByText("工具详情", { exact: true }).click();
    await expect(timeline.getByRole("heading", { name: "调用参数" })).toBeVisible();
    await timeline.getByText("执行结果", { exact: true }).click();
    await expect(timeline.locator("pre").last()).toContainText(plan.goal);
    if (load === 0) await page.reload();
  }
});

test("checkpoint-only turns keep separate processes attached to their own answers", async ({ page }) => {
  await setup(page, [...checkpoint("1", ""), ...checkpoint("2", "")], []);
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线")).toHaveCount(2);
  const answers = page.locator("article").filter({ has: page.getByLabel("研究时间线") });
  await expect(answers).toHaveCount(2);
  for (const answer of await answers.all()) {
    await expect(answer.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
    await expect(answer.getByLabel("研究任务规划")).toContainText(plan.goal);
    await expect(answer.getByText("先整理目标和约束，再确认需要补充的研究证据。", { exact: true })).toHaveCount(1);
  }
});

test("live and historical copies of events reconcile with checkpoint calls", async ({ page }) => {
  const events = [event(1, "tool.started", { tool_name: "plan_research_task", tool_call_id: "c1", arguments: plan }), event(2, "tool.finished", { tool_name: "plan_research_task", tool_call_id: "c1", status: "ok", output: { plan } })];
  await setup(page, checkpoint(), [...events, events[1]], true);
  await page.goto("/chat");
  await expect(page.getByLabel("研究时间线")).toHaveCount(1);
  await expect(page.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
  await page.reload();
  await expect(page.getByText("研究任务规划完成", { exact: true })).toHaveCount(1);
});

test("structured parameters, results and complete logs stay readable without private fields", async ({ page }) => {
  const events = [
    event(1, "model.message", { content: "读取项目材料，核对研究约束。", reasoning_content: "PRIVATE_MODEL", tool_calls: [{ id: "read1", name: "project_material_read", args: { material_id: "material1", options: { pages: [1, 2], include_tables: true }, api_key: "PRIVATE_KEY" } }] }),
    event(2, "tool.started", { tool_call_id: "read1", tool_name: "project_material_read" }),
    event(3, "tool.finished", { tool_call_id: "read1", status: "ok", duration_ms: 145, output: { summary: "已读取两页材料，提取实验资源与评测约束。", constraints: ["单张 GPU", "公开数据集"], reasoning_content: "PRIVATE_RESULT", auth: { access_token: "PRIVATE_TOKEN" } } }),
    event(4, "tool.finished", { tool_call_id: "compile1", tool_name: "workspace_compile", status: "ok", output: { compile: { exit_code: 0, output: "日志开始\n" + "编译日志\n".repeat(3000) + "日志末尾：编译成功" } } }),
  ];
  await setup(page, [message("answer", "assistant", "已核对材料中的约束。", { metadata: { run_id: "r1" } })], events);
  await page.goto("/chat");
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline).toContainText("已阅读研究资料");
  await expect(timeline).toContainText("145 毫秒");
  await timeline.getByText("工具详情", { exact: true }).first().click();
  await expect(timeline).toContainText('"include_tables": true');
  await timeline.getByText("执行结果", { exact: true }).first().click();
  await expect(timeline).toContainText("单张 GPU");
  await expect(timeline).not.toContainText("PRIVATE_");
  await timeline.getByText("工具详情", { exact: true }).last().click();
  await timeline.getByText("执行日志", { exact: true }).click();
  await expect(timeline.locator("pre").last()).toContainText("日志末尾：编译成功");
});

test("errors, unknown outcomes and missing results do not imply success", async ({ page }) => {
  await setup(page, [message("answer", "assistant", "有两项操作需要核对。", { metadata: { run_id: "r1" } })], [event(1, "tool.failed", { tool_name: "paper_search", tool_call_id: "c1", status: "failed", error: "论文库暂时不可用" }), event(2, "tool.finished", { tool_name: "sandbox_execute", tool_call_id: "c2", status: "unknown" })]);
  await page.goto("/chat");
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline).toContainText("研究操作失败");
  await expect(timeline).toContainText("论文库暂时不可用");
  await expect(timeline).toContainText("结果未知，等待协调恢复");
  await timeline.getByText("工具详情", { exact: true }).first().click();
  await expect(timeline).toContainText("此条历史未记录详细执行结果。");
});

test("process details fit desktop, tablet and phone widths", async ({ page }) => {
  await setup(page, checkpoint(), [event(1, "tool.finished", { tool_name: "plan_research_task", tool_call_id: "c1", status: "ok", duration_ms: 8, arguments: plan, output: { plan } })]);
  await page.goto("/chat");
  await page.getByLabel("研究时间线").getByText("工具详情", { exact: true }).click();
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByLabel("研究任务规划")).toBeVisible();
    const fits = await page.getByLabel("研究时间线").evaluate((el) => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= window.innerWidth);
    expect(fits).toBe(true);
    await page.screenshot({ path: `test-results/research-process-${width}.png`, fullPage: true });
  }
});

test("call IDs are scoped by run and ambiguous legacy calls are never guessed", () => {
  const messages = [...checkpoint("1", "r1"), ...checkpoint("2", "r2")];
  messages[1].metadata = { run_id: "r1" };
  messages[5].metadata = { run_id: "r2" };
  messages[5].tool_calls![0].id = "c1";
  messages[6].tool_call_id = "c1";
  const { groups } = researchProcessGroups(messages, [], {});
  expect([...groups.keys()]).toEqual(["r1", "r2"]);
  expect(groups.get("r1")!.messages).toHaveLength(2);
  expect(groups.get("r2")!.messages).toHaveLength(2);
});
