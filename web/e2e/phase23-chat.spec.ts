import { expect, test, type Page } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";

test.use({ channel: process.env.PHASE23_BROWSER_CHANNEL ?? process.env.PHASE22_BROWSER_CHANNEL });
const date = "2026-10-16T00:00:00Z";
const markdown = "## 研究结论\n\n**核心发现**与 $x^2$。\n\n| 方法 | 得分 |\n| --- | --- |\n| A | 95 |\n\n> 引用说明\n\n```python\nprint('safe')\n```\n\n[危险链接](javascript:alert(1))\n\n<script>window.hacked=true</script>";
const event = (seq: number, type: string, payload: object) => ({ id: seq, run_id: "r1", seq, type, payload, status: null, event_key: null, parent_id: null, created_at: date });
const events = [event(1, "tool.started", { tool_call_id: "c1", tool_name: "paper_search", action: "search" }), event(2, "tool.finished", { tool_call_id: "c1", tool_name: "paper_search", action: "search", status: "ok", result_count: 1, resources: [{ id: "paper1", title: "真实论文标题", kind: "paper" }], duration_ms: 123 }), event(3, "tool.started", { tool_call_id: "c2", tool_name: "workspace_compile", action: "compile" }), event(4, "tool.failed", { tool_call_id: "c2", tool_name: "workspace_compile", action: "compile", status: "failed" })];
async function setup(page: Page, streaming = false, graph = false, direct = false) {
  const run = { id: "r1", thread_id: "t1", status: streaming ? "running" : "succeeded", done: !streaming, delivered: !streaming, state: {}, input: {}, output: null, error: null };
  await page.route("**/api/v2/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "测试", project_id: "p1", metadata: {}, updated_at: date }];
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "论文项目" }];
    if (path.endsWith("/messages")) body = { checkpoint_id: "cp1", next_cursor: null, messages: streaming ? [] : [{ id: "m1", role: "assistant", content: markdown, metadata: { run_id: "r1" }, answer: { summary: markdown, experiments: [{ id: "e1", title: "消融", objective: "**验证目标**", rationale: "[来源](/library/paper1)", methods: [], datasets: [], evaluation: "$a+b$", evidence_ids: [] }] } }] };
    if (path.endsWith("/messages") && graph) {
      const left = { paper_id: "p-new", chunk_id: "s1", method: "Method C", metric: "F1", value: "92", dataset: "SQuAD", evidence_quote: "Method C reports F1 92.", field_evidence: { dataset: [{ chunk_id: "header", quote: "Table 1 reports scores on SQuAD." }] } };
      const right = { ...left, paper_id: "p-base", chunk_id: "s2", method: "Method B", value: "90", evidence_quote: "Method B reports F1 90." };
      body = { checkpoint_id: "cp1", next_cursor: null, messages: [
        { id: "call", role: "assistant", content: "", metadata: { run_id: "r1" }, tool_calls: [{ id: "graph1", name: direct ? "search_chunks" : "postgres_graph_query", args: {} }] },
        { id: "receipt", role: "tool", name: direct ? "search_chunks" : "postgres_graph_query", tool_call_id: "graph1", metadata: { run_id: "r1" }, content: JSON.stringify({ status: "ok", output: {
          graph: direct ? {} : {
            method_lineage: { claims: [
              { id: "a", subject: "Method C", baseline: "Method B", predicate: "BASED_ON", paper_id: "p-new", chunk_id: "s1", quote: "Method C builds on Method B." },
              { id: "b", subject: "Method B", baseline: "Method A", predicate: "ADAPTS", paper_id: "p-base", chunk_id: "s2", quote: "Method B builds on Method A." },
            ], paths: [{ methods: ["Method C", "Method B", "Method A"], claim_ids: ["a", "b"] }] },
            experiment_comparison: { comparisons: [{ left, right, status: "different_conditions", different: ["split"], missing: ["protocol"] }] },
          },
          graph_retrieval: direct ? { status: "ready", truncated: true, claims: [{ id: "direct", predicate: "USES_COMPONENT", subject: "Method C", baseline: "CLIP", paper_id: "p-new", chunk_id: "s1", quote: "Method C uses CLIP as its encoder component." }] } : undefined,
          evidence: [{ ...left, title: "方法 C 论文", metadata: { page_start: 4 } }, { ...right, title: "方法 B 论文" }, { paper_id: "p-new", chunk_id: "header", title: "实验表格出处", metadata: { page_start: 5 } }],
        } }) },
        { id: "answer", role: "assistant", content: "已找到两篇论文的证据。", metadata: { run_id: "r1" } },
      ] };
    }
    if (path.endsWith("/state")) body = { active_run: streaming ? run : null, delivery: streaming ? [] : [run], queue: [], interrupts: [] };
    if (path.endsWith("/runs/r1")) body = run;
    if (path.endsWith("/events")) body = [...events, events[1], ...(streaming ? [event(5, "answer.started", { message_id: "m1", generation_id: "g1" }), event(6, "answer.delta", { message_id: "m1", generation_id: "g1", offset: 0, text: markdown })] : [])];
    if (path.endsWith("/events/stream")) { await route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }); return; }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
}

test("historical Markdown, math and cards are safe; real timeline calls survive refresh without duplicates", async ({ page }) => {
  await setup(page); await page.goto("/chat");
  await expect(page.getByRole("heading", { name: "研究结论" })).toBeVisible();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page.locator(".katex")).toHaveCount(2);
  await expect(page.locator("strong").filter({ hasText: "验证目标" })).toBeVisible();
  await expect(page.locator('a[href^="javascript:"]')).toHaveCount(0);
  await expect(page.locator(".research-markdown script")).toHaveCount(0);
  const timeline = page.getByLabel("研究时间线");
  await expect(timeline.getByText("找到 1 篇相关论文", { exact: false })).toHaveCount(1);
  await expect(timeline.getByText("编译失败", { exact: true })).toHaveCount(1);
  await timeline.getByText("工具详情").first().click();
  await expect(timeline.getByRole("link", { name: "真实论文标题" })).toHaveAttribute("href", "/library/paper1");
  await page.reload(); await expect(page.getByLabel("研究时间线").getByText("找到 1 篇相关论文", { exact: false })).toHaveCount(1);
});

test("streamed Markdown uses the same renderer", async ({ page }) => {
  await setup(page, true); await page.goto("/chat");
  await expect(page.getByRole("heading", { name: "研究结论" })).toBeVisible();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page.getByLabel("研究时间线").getByText("编译失败", { exact: true })).toHaveCount(1);
});

test("relationship evidence shows cited paths and non-comparable conditions on mobile and after reload", async ({ page }) => {
  await setup(page, false, true);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/chat");
  const evidence = page.getByText("关系证据", { exact: true });
  await evidence.click();
  await expect(page.getByText("Method C → Method B → Method A")).toBeVisible();
  await expect(page.getByText("实验条件不同")).toBeVisible();
  await expect(page.getByText("Method C · 基于 · Method B", { exact: true })).toBeVisible();
  await page.getByText("字段来源", { exact: true }).first().click();
  await expect(page.getByRole("link", { name: "实验表格出处" }).first()).toBeVisible();
  await expect(page.getByText("各跳关系来自来源论文，不代表跨论文的整体性能排名。", { exact: true })).toBeVisible();
  await expect(page.getByText("缺失条件：实验协议")).toBeVisible();
  await expect(page.getByRole("link", { name: "方法 C 论文" }).first()).toHaveAttribute("href", "/library/p-new");
  await page.reload();
  await evidence.click();
  await expect(page.getByText("Method B builds on Method A.", { exact: true })).toBeVisible();
  const panel = evidence.locator("..");
  expect(await panel.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(
    await panel.evaluate((element) => element.clientWidth + 1),
  );
  await mkdir("test-results/graph-quality", { recursive: true });
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await panel.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
    await page.screenshot({ path: `test-results/graph-quality/relations-${width}.png`, fullPage: true });
    const fieldDetails = page.getByText("字段来源", { exact: true }).first();
    if (!(await fieldDetails.locator("..").getAttribute("open"))) {
      // Native details uses the empty string for an open boolean attribute.
      if (!(await fieldDetails.locator("..").evaluate((element) => (element as HTMLDetailsElement).open))) await fieldDetails.click();
    }
    await page.getByRole("link", { name: "实验表格出处" }).first().scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/graph-quality/fields-${width}.png`, fullPage: true });
    await evidence.scrollIntoViewIfNeeded();
  }
  const snapshot = await page.content();
  await writeFile("test-results/graph-quality/snapshot.html", snapshot.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "").replace("<head>", `<head><base href="${page.url()}">`));
});

test("entity-entry evidence exposes the typed relation and coverage on refresh", async ({ page }) => {
  await setup(page, false, true, true);
  await page.goto("/chat");
  for (let load = 0; load < 2; load++) {
    await page.getByText("关系证据", { exact: true }).click();
    await expect(page.getByText("关系：使用组件", { exact: true })).toBeVisible();
    await expect(page.getByText("关系证据已达到本次检索上限，结果可能不完整。", { exact: true })).toBeVisible();
    await expect(page.getByText("Method C uses CLIP as its encoder component.", { exact: true })).toBeVisible();
    if (load === 0) await page.reload();
  }
});
