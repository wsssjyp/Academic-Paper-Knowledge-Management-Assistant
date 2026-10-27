import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge" });
const date = "2026-10-27T00:00:00Z";
const paper = { paper_id: "paper1", title: "可读的论文标题", authors: ["Alice"], year: 2026, abstract: "论文摘要", status: "indexed", tags: {}, filename: "paper.pdf" };
async function setup(page: Page) {
  const fixture = { graphFails: false, patchDelay: false, deletes: 0, creates: 0, patches: [] as string[], runs: [] as object[], threads: [
    { id: "t1", title: "研究一", project_id: "p1", updated_at: date, archived_at: null as string | null },
    { id: "t2", title: "研究二", project_id: "p1", updated_at: date, archived_at: null as string | null },
  ] };
  await page.route("**/api/v2/**", async (route) => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname;
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "user" };
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "项目一" }];
    if (path === "/api/v2/papers") body = [paper];
    if (path === "/api/v2/papers/paper1") {
      body = paper;
      if (req.method() === "DELETE") { fixture.deletes++; await new Promise((resolve) => setTimeout(resolve, 500)); await route.fulfill({ status: 204 }); return; }
    }
    if (path.endsWith("/graph")) {
      if (fixture.graphFails) { await route.fulfill({ status: 503, json: { detail: "关系服务暂不可用" } }); return; }
      body = { paper, nodes: [{ id: "paper1", type: "Paper", title: paper.title }, { id: "d1", type: "Direction", name: "机器学习" }], edges: [{ source: "paper1", target: "d1", type: "BELONGS_TO" }] };
    }
    if (path === "/api/v2/threads") {
      if (req.method() === "POST") { fixture.creates++; await new Promise((resolve) => setTimeout(resolve, 400)); body = { ...fixture.threads[0], id: "new1", title: "新会话" }; }
      else body = fixture.threads.filter((thread) => !!thread.archived_at === (url.searchParams.get("archived") === "true"));
    }
    if (path.match(/\/threads\/t[12]$/) && req.method() === "PATCH") { fixture.patches.push(path); if (fixture.patchDelay) await new Promise((resolve) => setTimeout(resolve, 500)); const data = req.postDataJSON(); const thread = fixture.threads.find((item) => path.endsWith(item.id))!; if (data.archived !== undefined) thread.archived_at = data.archived ? date : null; if (data.title) thread.title = data.title; body = thread; }
    if (path.endsWith("/state")) body = { active_run: null, queue: [], delivery: [], interrupts: [] };
    if (path.endsWith("/messages")) body = { messages: [{ id: "m1", role: "assistant", content: "", answer: { summary: "摘要", experiments: [{ id: "e1", title: "实验标题", objective: "目标", rationale: "依据", methods: ["方法"], datasets: ["数据"], evaluation: "准确率", evidence_ids: ["ref1"] }], citations: [{ evidence_id: "ref1", title: paper.title, paper_id: "paper1", location: "第 2 页" }], risks: ["样本不足"], next_steps: ["补充数据"] }, metadata: {}, created_at: date }], checkpoint_id: "cp", next_cursor: null };
    if (path.endsWith("/runs") && req.method() === "POST") { fixture.runs.push(req.postDataJSON()); body = { id: "r1", thread_id: "t1", status: "succeeded", done: true, delivered: true }; }
    if (path.endsWith("/sandbox") || path.endsWith("/sandbox/prepare")) body = { status: "disabled" };
    await route.fulfill({ json: body });
  });
  return fixture;
}

test("paper delete confirms impact and disables pending row", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/library");
  page.once("dialog", (dialog) => dialog.dismiss()); await page.getByRole("button", { name: "删除论文", exact: true }).click(); expect(fixture.deletes).toBe(0);
  page.once("dialog", (dialog) => { expect(dialog.message()).toContain(paper.title); expect(dialog.message()).toContain("无法撤销"); return dialog.accept(); });
  await page.getByRole("button", { name: "删除论文", exact: true }).click();
  await expect(page.getByRole("button", { name: "正在删除论文" })).toBeDisabled();
  await expect(page.getByRole("link", { name: paper.title })).toHaveCount(0); expect(fixture.deletes).toBe(1);
});

test("paper detail survives graph failure and retries readable relations", async ({ page }) => {
  const fixture = await setup(page); fixture.graphFails = true; await page.goto("/library/paper1");
  await expect(page.getByRole("heading", { name: paper.title })).toBeVisible(); await expect(page.getByText(paper.abstract)).toBeVisible();
  await expect(page.getByRole("button", { name: "重试关系加载" })).toBeVisible();
  fixture.graphFails = false; await page.getByRole("button", { name: "重试关系加载" }).click();
  await expect(page.getByText("所属方向", { exact: true })).toBeVisible(); await expect(page.getByText("机器学习", { exact: true })).toBeVisible();
});

test("deep links, independent drafts, complete copy and target row archive", async ({ page, context }) => {
  const fixture = await setup(page); await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/chat?thread_id=t2"); await expect(page.getByRole("heading", { name: "研究二", exact: true })).toBeVisible();
  await page.getByLabel("研究消息").fill("二的未发送草稿"); await page.getByRole("button", { name: /^研究一 / }).click();
  await expect(page.getByLabel("研究消息")).toHaveValue(""); await page.getByLabel("研究消息").fill("一的草稿");
  await page.getByRole("button", { name: /^研究二 / }).click(); await expect(page.getByLabel("研究消息")).toHaveValue("二的未发送草稿");
  await page.getByRole("button", { name: "复制", exact: true }).click(); await expect(page.getByRole("button", { name: "已复制", exact: true })).toBeVisible();
  const copied = await page.evaluate(() => navigator.clipboard.readText()); for (const text of ["实验标题", "第 2 页", "样本不足", "补充数据"]) expect(copied).toContain(text);
  await page.getByRole("button", { name: "研究一的更多操作" }).click(); await page.getByLabel("研究一的操作").getByRole("button", { name: "归档会话" }).click();
  await expect.poll(() => fixture.patches).toEqual(["/api/v2/threads/t1"]); await expect(page.getByRole("heading", { name: "研究二", exact: true })).toBeVisible();
  await expect(page.getByLabel("研究消息")).toHaveValue("二的未发送草稿"); await page.getByRole("button", { name: "撤销", exact: true }).click();
  await expect(page.getByRole("button", { name: "研究一的更多操作" })).toBeVisible();
  await page.reload(); await expect(page.getByRole("heading", { name: "研究二", exact: true })).toBeVisible();
  await page.screenshot({ path: "../.taste-skill/ui-fixes/chat-desktop.png", fullPage: true });
});

test("new thread locks creation and shortcut respects IME", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/chat");
  await page.getByLabel("新会话项目").selectOption("p1"); await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await expect(page.getByRole("button", { name: "新建会话", exact: true })).toBeDisabled(); await expect.poll(() => fixture.creates).toBe(1); await expect(page.getByRole("heading", { name: "新会话", exact: true })).toBeVisible();
  await page.getByRole("button", { name: /^研究一 / }).click(); await page.getByLabel("研究消息").fill("研究问题");
  await page.getByLabel("研究消息").dispatchEvent("keydown", { key: "Enter", ctrlKey: true, isComposing: true }); expect(fixture.runs).toHaveLength(0);
  await page.getByLabel("研究消息").press("Control+Enter"); await expect.poll(() => fixture.runs.length).toBe(1);
});

test("graph title lookup clears stale results on failure", async ({ page }) => {
  const fixture = await setup(page); await page.goto("/graph?paper_id=paper1"); await expect(page.getByText("所属方向", { exact: true })).toBeVisible();
  fixture.graphFails = true; await page.getByLabel("论文标题或 ID").fill(paper.title); await page.getByRole("button", { name: "查询", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "图谱加载失败" })).toContainText("关系服务暂不可用"); await expect(page.getByText("所属方向", { exact: true })).toHaveCount(0);
});


test("conversation navigation works at desktop tablet and phone widths", async ({ page }) => {
  await setup(page);
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 }); await page.goto("/chat");
    await expect(page.getByRole("heading", { name: "研究一", exact: true })).toBeVisible();
    if (width < 1024) await page.getByRole("button", { name: "会话列表", exact: true }).click();
    await page.getByRole("button", { name: "研究二的更多操作" }).click();
    await expect(page.getByLabel("研究二的操作")).toBeVisible();
    await page.screenshot({ path: `../.taste-skill/ui-fixes/chat-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.getByRole("button", { name: /^研究二 / }).click();
    await expect(page.getByRole("heading", { name: "研究二", exact: true })).toBeVisible();
    if (width < 1024) await expect(page.getByRole("button", { name: "关闭抽屉遮罩" })).toHaveCount(0);
  }
});


test("pending archive refresh uses the list selected when it completes", async ({ page }) => {
  const fixture = await setup(page); fixture.patchDelay = true;
  await page.goto("/chat?thread_id=t2");
  await page.getByRole("button", { name: "研究一的更多操作" }).click();
  await page.getByLabel("研究一的操作").getByRole("button", { name: "归档会话" }).click();
  await expect.poll(() => fixture.patches.length).toBe(1);
  await page.getByRole("button", { name: "已归档", exact: true }).click();
  await expect(page.getByRole("heading", { name: "研究一", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "研究二的更多操作" })).toHaveCount(0);
  await expect(page.getByText("该会话已归档，恢复后可继续发送。", { exact: true })).toBeVisible();
});
