import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE22_BROWSER_CHANNEL ?? process.env.PHASE20_BROWSER_CHANNEL });
const timestamp = "2026-10-16T00:00:00Z";
const project = { id: "p1", name: "研究项目", current_version_id: "v1", template_version: "generic", created_at: timestamp };
const thread = { id: "t1", title: "方法比较", user_id: "u1", project_id: "p1", graph_version: "agent-state-v1", archived_at: null, metadata: {}, created_at: timestamp, updated_at: timestamp };
const run = { id: "r1", thread_id: "t1", user_id: "u1", status: "queued", mode: "normal", kind: "async", done: false, delivered: false, delivery_status: "pending", artifact_id: null, parent_run_id: null, input: { goal: "新的研究问题" }, output: null, state: {}, error: null, queue_sequence: 1, created_at: timestamp, updated_at: timestamp, done_at: null, delivered_at: null };
async function setup(page: Page) {
  await page.route("**/api/v2/**", async (route) => {
    const url = new URL(route.request().url()), path = url.pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "researcher", display_name: "研究者" };
    if (path === "/api/v2/workspaces") body = [project];
    if (path === "/api/v2/workspaces/p1/draft") body = { revision: 0, revision_id: "d0", base_version_id: "v1", main_file: "main.tex", files: { "main.tex": "Linked project draft" }, assets: {}, candidate_ids: [], conflicts: [] };
    if (path === "/api/v2/workspaces/p1/files") body = [{ path: "main.tex", content: "Linked project draft", version_id: "v1" }];
    if (path === "/api/v2/workspaces/p1/compilations/latest") body = { latest: null, last_successful: null };
    if (path === "/api/v2/threads") body = url.searchParams.has("archived") ? [] : [thread];
    if (path === "/api/v2/papers") body = [{ paper_id: "paper1", title: "真实论文依据" }];
    if (path.endsWith("/materials")) body = [{ id: "material1", filename: "notes.pdf", size_bytes: 1024 }];
    if (path.endsWith("/messages")) body = { messages: [], checkpoint_id: "cp1", next_cursor: null };
    if (path.endsWith("/state")) body = { thread_id: "t1", project_id: "p1", graph_version: "agent-state-v1", checkpoint_id: "cp1", active_run: null, queue: [], delivery: [], interrupts: [], tasks: [], subagents: [] };
    if (path.includes("/memory/achievement")) body = { project_id: "p1", revision: 1, content: "研究笔记", sync_status: "synced", update_jobs: [], sources: {} };
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
}

test("legacy pages redirect to the unified chat and navigation has one entry", async ({ page }) => {
  await setup(page);
  for (const legacy of ["/agent", "/recommendations"]) { await page.goto(legacy); await expect(page).toHaveURL(/\/chat$/); }
  await expect(page.getByRole("navigation").getByRole("link", { name: "研究对话" })).toBeVisible();
  await expect(page.getByRole("navigation").getByRole("link", { name: "实验建议" })).toHaveCount(0);
});

test("research selections are frozen into async queued input", async ({ page }) => {
  await setup(page);
  let payload: Record<string, unknown> | undefined;
  await page.route("**/api/v2/threads/t1/runs", async (route) => { payload = route.request().postDataJSON(); await route.fulfill({ contentType: "application/json", body: JSON.stringify(run) }); });
  await page.goto("/chat");
  await page.getByRole("button", { name: "引用材料", exact: false }).click();
  await page.getByRole("checkbox", { name: "notes.pdf", exact: false }).check();
  await page.getByText("真实论文依据", { exact: true }).click();
  await page.getByLabel("外部检索").check();
  await page.getByLabel("研究消息").fill("新的研究问题");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => payload?.research_options).toEqual({ allow_external_search: true, retrieval_top_k: 5, selected_paper_ids: ["paper1"], selected_material_ids: ["material1"] });
  expect(payload?.kind).toBe("async"); expect(payload?.mode).toBe("normal"); expect(payload?.project_id).toBe("p1");
  await expect(page.getByLabel("消息记录")).not.toContainText("你新的研究问题");
});

test("validated experiment cards survive historical message loading and old JSON stays readable", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/threads/t1/messages*", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ checkpoint_id: "cp1", next_cursor: null, messages: [
    { id: "m1", role: "assistant", content: '{"summary":"旧会话说明","experiments":[{"title":"不可渲染旧结构"}]}', metadata: {} },
    { id: "m2", role: "assistant", content: "回答", metadata: {}, answer: { summary: "建议先做小规模验证", experiments: [{ id: "exp1", title: "消融实验", objective: "判断模块贡献", rationale: "已有论文证据", methods: ["消融"], datasets: ["公开数据集"], evaluation: "准确率与方差", evidence_ids: ["e1"] }], citations: [{ evidence_id: "e1", paper_id: "paper1", title: "真实论文依据" }], risks: ["样本不足"], next_steps: ["比较第二个方案"] } },
    { id: "tool1", role: "tool", name: "paper_search", content: "private tool payload", metadata: {} }
  ] }) }));
  await page.goto("/chat");
  await expect(page.getByText("旧会话说明", { exact: true })).toBeVisible();
  await expect(page.getByText("方案 1 · 消融实验")).toBeVisible();
  await expect(page.getByText("private tool payload")).toHaveCount(0);
  await expect(page.getByText("不可渲染旧结构")).toHaveCount(0);
  await page.reload(); await expect(page.getByText("方案 1 · 消融实验")).toBeVisible();
  await page.screenshot({ path: "test-results/phase22-desktop.png", fullPage: true });
});

test("archived threads are read only and restore through owned thread endpoint", async ({ page }) => {
  await setup(page);
  let restored: unknown;
  await page.route("**/api/v2/threads?archived=true", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify([{ ...thread, archived_at: timestamp }]) }));
  await page.route("**/api/v2/threads/t1", async (route) => { restored = route.request().postDataJSON(); await route.fulfill({ contentType: "application/json", body: JSON.stringify(thread) }); });
  await page.goto("/chat"); await page.getByRole("button", { name: "已归档", exact: true }).click();
  await expect(page.getByText("该会话已归档，恢复后可继续发送。")).toBeVisible();
  await page.getByText("会话管理", { exact: true }).click(); await page.getByRole("button", { name: "恢复会话" }).click();
  await expect.poll(() => restored).toEqual({ archived: false });
});

test("interrupted execution stops polling and the conversation can be archived", async ({ page }) => {
  await setup(page);
  let archived = false, runReads = 0;
  await page.route("**/api/v2/threads", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify(archived ? [] : [thread]) }));
  await page.route("**/api/v2/threads/t1/runs", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify(run) }));
  await page.route("**/api/v2/runs/r1", async (route) => {
    runReads++;
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ ...run, status: "interrupted", error: "Execution stopped" }) });
  });
  await page.route("**/api/v2/threads/t1", async (route) => {
    expect(route.request().postDataJSON()).toEqual({ archived: true });
    archived = true;
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ ...thread, archived_at: timestamp }) });
  });
  await page.goto("/chat");
  await page.getByRole("textbox", { name: "研究消息", exact: true }).fill("test interruption");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => runReads).toBeGreaterThan(0);
  await expect(page.getByRole("button", { name: "停止", exact: true })).toHaveCount(0);
  await page.clock.install();
  const stoppedReads = runReads;
  await page.clock.fastForward(15_000);
  expect(runReads).toBe(stoppedReads);
  await page.getByText("会话管理", { exact: true }).click();
  await page.getByRole("button", { name: "归档会话", exact: true }).click();
  await expect.poll(() => archived).toBe(true);
});

test("candidate links open the conversation project in the draft workspace", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/threads/t1/messages*", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ checkpoint_id: "cp1", next_cursor: null, messages: [
    { id: "candidate-answer", role: "assistant", content: "候选已准备", metadata: {}, answer: { summary: "候选已准备", candidate_versions: [{ id: "candidate1" }] } }
  ] }) }));
  await page.goto("/chat");
  const link = page.getByRole("link", { name: "在论文草稿中查看并接受候选修改" });
  await expect(link).toHaveAttribute("href", "/draft?project_id=p1");
  await link.click();
  await expect(page.getByLabel("论文项目", { exact: true })).toHaveValue("p1");
  await expect(page.getByLabel("LaTeX 代码编辑器")).toContainText("Linked project draft");
});

test("mobile uses separate session and reference drawers", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 }); await setup(page); await page.goto("/chat");
  await expect(page.getByRole("complementary", { name: "项目与会话" })).toBeHidden();
  await page.getByRole("button", { name: "会话列表", exact: true }).click(); await expect(page.getByRole("complementary", { name: "项目与会话" })).toBeVisible();
  await page.getByLabel("关闭会话列表").click(); await page.getByRole("button", { name: "来源与材料", exact: true }).click();
  await expect(page.getByRole("complementary", { name: "研究辅助面板" })).toBeVisible(); await expect(page.getByRole("complementary", { name: "项目与会话" })).toBeHidden();
  await page.screenshot({ path: "test-results/phase22-mobile.png", fullPage: true });
});

test("stream replay deduplicates offsets over 100 events and marks aborted output", async ({ page }) => {
  await setup(page);
  const active = { ...run, status: "running" };
  await page.route("**/api/v2/threads/t1/state", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ thread_id: "t1", project_id: "p1", checkpoint_id: "cp1", active_run: active, queue: [], delivery: [], interrupts: [], tasks: [], subagents: [] }) }));
  await page.route("**/api/v2/runs/r1", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify(active) }));
  let seq = 0;
  const frame = (type: string, payload: Record<string, unknown>) => { seq++; return `event: ${type}\ndata: ${JSON.stringify({ id: seq, run_id: "r1", seq, type, payload: { run_id: "r1", message_id: "answer1", generation_id: "generation1", ...payload } })}\n\n`; };
  let stream = frame("answer.started", {});
  for (let offset = 0; offset < 120; offset++) { stream += frame("answer.delta", { offset, text: "文" }); if (offset === 40) stream += frame("answer.delta", { offset, text: "文" }); }
  stream += frame("answer.aborted", {});
  await page.route("**/api/v2/runs/r1/events/stream?**", async (route) => route.fulfill({ contentType: "text/event-stream", body: stream }));
  await page.goto("/chat");
  await expect(page.getByText("回答未完成", { exact: true })).toBeVisible();
  await expect(page.getByText("文".repeat(120), { exact: true })).toBeVisible();
  await expect(page.getByText("generation1", { exact: false })).toHaveCount(0);
});

test("healthy SSE pauses run polling and a disconnect restores it", async ({ page }) => {
  await setup(page);
  const active = { ...run, status: "running" };
  let polls = 0;
  await page.route("**/api/v2/threads/t1/state", async (route) => route.fulfill({ json: { thread_id: "t1", project_id: "p1", checkpoint_id: "cp1", active_run: active, queue: [], delivery: [], interrupts: [], tasks: [], subagents: [] } }));
  await page.route("**/api/v2/runs/r1", async (route) => { polls++; await route.fulfill({ json: active }); });
  await page.addInitScript(() => {
    class ControlledStream extends EventTarget {
      onopen?: () => void;
      onerror?: () => void;
      constructor() {
        super();
        setTimeout(() => { this.onopen?.(); window.dispatchEvent(new Event("test-stream-open")); }, 0);
        window.addEventListener("test-stream-disconnect", this.disconnect);
      }
      disconnect = () => this.onerror?.();
      close() { window.removeEventListener("test-stream-disconnect", this.disconnect); }
    }
    Object.defineProperty(window, "EventSource", { value: ControlledStream });
    window.addEventListener("test-stream-open", () => { document.documentElement.dataset.streamOpen = "true"; });
  });
  await page.clock.install();
  await page.goto("/chat");
  await expect(page.locator("html")).toHaveAttribute("data-stream-open", "true");
  await page.clock.runFor(3500);
  expect(polls).toBe(0);
  await page.evaluate(() => window.dispatchEvent(new Event("test-stream-disconnect")));
  await expect.poll(() => polls).toBeGreaterThan(0);
});

test("switching back to a running conversation restores its streamed answer", async ({ page }) => {
  await setup(page);
  const active = { ...run, status: "running" };
  await page.route("**/api/v2/threads", (route) => route.fulfill({ json: [thread, { ...thread, id: "t2", title: "其他研究" }] }));
  await page.route("**/api/v2/threads/t1/state", (route) => route.fulfill({ json: { thread_id: "t1", project_id: "p1", active_run: active, queue: [], delivery: [], interrupts: [], tasks: [], subagents: [] } }));
  await page.addInitScript(() => {
    const prefix = "已生成的回答";
    class ReplayStream extends EventTarget {
      onopen?: () => void;
      private readonly cursor: number;
      private readonly replay: number;
      constructor(url: string) {
        super();
        this.cursor = Number(new URL(url, window.location.href).searchParams.get("after_seq"));
        this.replay = window.setTimeout(() => {
          this.onopen?.();
          this.frame("answer.started", 1, {});
          this.frame("answer.delta", 2, { offset: 0, text: prefix });
        }, 0);
        window.addEventListener("test-answer-delta", this.append);
      }
      frame(type: string, seq: number, payload: Record<string, unknown>) {
        if (seq <= this.cursor) return;
        this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify({ run_id: "r1", type, seq,
          payload: { run_id: "r1", message_id: "answer1", generation_id: "generation1", ...payload } }) }));
      }
      append = () => this.frame("answer.delta", 3, { offset: Array.from(prefix).length, text: "和新增内容" });
      close() {
        window.clearTimeout(this.replay);
        window.removeEventListener("test-answer-delta", this.append);
      }
    }
    Object.defineProperty(window, "EventSource", { value: ReplayStream });
  });
  await page.goto("/chat?thread_id=t1");
  await expect(page.getByText("已生成的回答", { exact: true })).toBeVisible();
  await page.getByTitle("其他研究", { exact: true }).click();
  await expect(page.getByText("已生成的回答", { exact: true })).toHaveCount(0);
  await page.getByTitle("方法比较", { exact: true }).click();
  await expect(page.getByText("已生成的回答", { exact: true })).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event("test-answer-delta")));
  await expect(page.getByText("已生成的回答和新增内容", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("已生成的回答", { exact: true })).toBeVisible();
});

test("switching threads protects an unsaved work-note buffer", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/threads", async (route) => route.fulfill({ contentType: "application/json", body: JSON.stringify([thread, { ...thread, id: "t2", title: "其他研究" }]) }));
  await page.goto("/chat");
  await page.getByRole("button", { name: "来源与材料", exact: true }).click();
  await page.getByRole("button", { name: "工作笔记", exact: true }).click();
  await page.getByLabel("项目工作笔记内容").fill("未保存的重要思路");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("button", { name: "其他研究", exact: false }).click();
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue("未保存的重要思路");
  await expect(page.getByRole("heading", { name: "方法比较", exact: true })).toBeVisible();
});
