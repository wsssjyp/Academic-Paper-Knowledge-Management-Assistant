import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PHASE20_BROWSER_CHANNEL ?? "msedge" });

async function setup(page: Page) {
  const state = { reject: false, payload: null as Record<string, unknown> | null, note: {
    revision: 4, content: "## 章节进度：绪论\n状态：初稿", sync_status: "synced", update_jobs: [], sources: {},
    current_draft_revision: 2, chapters_stale: false, draft_reference: { main_file: "template.tex", draft_revision: 2 },
    chapters: [{ id: "intro", title: "绪论", path: "template.tex", line: 3, source_revision: 2, observed_revision: 2,
      status: "初稿", confirmed: false, thinking: "待核对论证顺序", completed: "背景初稿", remaining: "补充引用", next_action: "核对来源" }],
  } };
  await page.route("**/api/v2/**", async route => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (path.endsWith("/auth/me")) json = { id: "u", username: "test" };
    if (path === "/api/v2/workspaces") json = [{ id: "p1", name: "论文项目", current_version_id: "v1" }];
    if (path.endsWith("/draft")) json = { revision: 2, base_version_id: "v1", main_file: "template.tex", files: { "template.tex": "Private thesis body" }, assets: {}, candidate_ids: [], conflicts: [] };
    if (path.endsWith("/compilations/latest")) json = { latest: null, last_successful: null };
    if (path.endsWith("/memory/achievement")) json = state.note;
    if (path.endsWith("/chapters/intro")) {
      state.payload = route.request().postDataJSON();
      if (state.reject) { await route.fulfill({ status: 409, json: { detail: "Draft changed; synchronize chapter notes before confirming progress" } }); return; }
      state.note.revision++;
      state.note.chapters[0] = { ...state.note.chapters[0], ...state.payload, confirmed: state.payload?.status === "已确认" };
      json = { revision: state.note.revision, chapter: state.note.chapters[0] };
    }
    await route.fulfill({ json });
  });
  await page.goto("/draft?project_id=p1");
  await page.getByRole("button", { name: "工作笔记与历史", exact: true }).click();
  await expect(page.getByText("正文长期记忆：", { exact: false })).toContainText("template.tex");
  await page.getByLabel("章节进度 绪论", { exact: true }).locator("summary").click();
  return state;
}

test("chapter progress saves versioned human decisions without thesis body", async ({ page }) => {
  const state = await setup(page);
  await page.getByLabel("绪论 完成状态", { exact: true }).selectOption("已确认");
  await page.getByLabel("绪论 写作思路", { exact: true }).fill("先说明问题，再引出研究目标");
  await page.getByRole("button", { name: "保存本章进度", exact: true }).click();
  await expect.poll(() => state.payload?.status).toBe("已确认");
  expect(state.payload?.base_revision).toBe(4);
  expect(state.payload?.draft_revision).toBe(2);
  expect(JSON.stringify(state.payload)).not.toContain("Private thesis body");
  await page.reload();
  await page.getByRole("button", { name: "工作笔记与历史", exact: true }).click();
  await page.getByLabel("章节进度 绪论", { exact: true }).locator("summary").click();
  await expect(page.getByLabel("绪论 完成状态", { exact: true })).toHaveValue("已确认");
  await expect(page.getByLabel("绪论 写作思路", { exact: true })).toHaveValue("先说明问题，再引出研究目标");
});

test("draft conflict keeps unsaved chapter thinking", async ({ page }) => {
  const state = await setup(page); state.reject = true;
  await page.getByLabel("绪论 写作思路", { exact: true }).fill("Unsaved chapter plan");
  await page.getByRole("button", { name: "保存本章进度", exact: true }).click();
  await expect(page.getByLabel("写作辅助面板").getByRole("alert")).toContainText("Draft changed");
  await expect(page.getByLabel("绪论 写作思路", { exact: true })).toHaveValue("Unsaved chapter plan");
  await expect(page.getByRole("button", { name: "保存本章进度", exact: true })).toBeEnabled();
});

test("freeform notes retain dirty text and original revision on refresh conflict", async ({ page }) => {
  const state = await setup(page);
  await page.getByLabel("项目工作笔记内容").fill("Human unsaved research constraint");
  state.note.revision = 5;
  state.note.content = "New server note";
  await page.getByRole("button", { name: "刷新同步状态", exact: true }).click();
  await expect(page.getByText("服务器已有更新", { exact: false })).toBeVisible();
  let payload: Record<string, unknown> | null = null;
  await page.route("**/api/v2/memory/achievement", async route => {
    payload = route.request().postDataJSON();
    await route.fulfill({ status: 409, json: { detail: "Base revision has changed" } });
  });
  await page.getByRole("button", { name: "保存工作笔记", exact: true }).click();
  await expect(page.getByLabel("写作辅助面板").getByRole("alert")).toContainText("Base revision has changed");
  expect((payload as Record<string, unknown> | null)?.base_revision).toBe(4);
  await expect(page.getByLabel("项目工作笔记内容")).toHaveValue("Human unsaved research constraint");
});
