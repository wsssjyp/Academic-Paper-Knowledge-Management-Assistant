import { expect, test, type Page } from "@playwright/test";
import type { MemoryEntry } from "../lib/types";
import { writeFile, mkdir, readFile } from "node:fs/promises";
import path from "node:path";

test.use({ channel: process.env.PHASE26_BROWSER_CHANNEL ?? "msedge" });
const date = "2026-10-28T08:00:00Z";
function entry(id: string, content: string, extra: Partial<MemoryEntry> = {}): MemoryEntry {
  return { id, project_id: "p1", scope: "project", kind: "fact", content, fact_key: id, revision: 1, status: "active", pinned: false, source_time: date, valid_from: date, valid_until: null, metadata: {}, ...extra };
}

async function setup(page: Page, initial: MemoryEntry[]) {
  const state = { entries: initial, edits: [] as Record<string, unknown>[], actions: [] as { id: string; action: string; payload: Record<string, unknown> }[], conflict: false, mode: "on", delaySources: null as null | Promise<void>, sourceJobs: [] as { id: string; status: string; attempts: number; error: string | null; source_event_id: string }[], sourceRetries: [] as Record<string, unknown>[] };
  await page.route("**/api/v2/**", async route => {
    const url = new URL(route.request().url()), pathname = url.pathname, method = route.request().method();
    let json: unknown = [];
    if (pathname.endsWith("/auth/me")) json = { id: "u", username: "memory-reviewer" };
    if (pathname === "/api/v2/workspaces") json = [{ id: "p1", name: "图神经网络论文", current_version_id: "v1" }, { id: "p2", name: "检索实验论文", current_version_id: "v2" }];
    if (pathname.endsWith("/draft")) json = { revision: 2, base_version_id: "v1", main_file: "main.tex", files: { "main.tex": "\\documentclass{article}\n\\begin{document}研究草稿\\end{document}" }, assets: {}, candidate_ids: [], conflicts: [] };
    if (pathname.endsWith("/compilations/latest")) json = { latest: null, last_successful: null };
    if (pathname.endsWith("/memory/achievement")) json = { revision: 4, content: "## 研究约束\n原始自由笔记", sync_status: "synced", update_jobs: [], sources: {}, chapters: [] };
    if (/\/memory\/projects\/[^/]+\/status$/.test(pathname)) json = { mode: state.mode, extraction: { pending: 1, failed: state.sourceJobs.filter(job => job.status === "failed").length }, index: { pending: 2, failed: 0 }, degraded: true, watermark: { latest_applied_event: "event-28", has_gaps: true }, source_jobs: state.sourceJobs };
    if (pathname === "/api/v2/memory/source-jobs/sjob/retry") {
      state.sourceRetries.push(route.request().postDataJSON());
      state.sourceJobs[0] = { ...state.sourceJobs[0], status: "pending", attempts: 0, error: null };
      json = { id: "sjob", status: "pending" };
    }
    if (pathname === "/api/v2/memory/entries") {
      if (method === "GET") {
        const statuses = (url.searchParams.get("status") ?? "").split(","), project = url.searchParams.get("project_id");
        json = { items: state.entries.filter(item => (item.project_id === project || url.searchParams.get("include_global") === "true" && item.scope === "global") && statuses.includes(item.status)), next_cursor: null };
      } else {
        const payload = route.request().postDataJSON(); state.edits.push(payload);
        const created = entry("created", payload.content, { project_id: payload.scope === "global" ? null : payload.project_id, kind: payload.kind, fact_key: payload.fact_key, scope: payload.scope });
        state.entries.push(created); json = created;
      }
    }
    const source = pathname.match(/\/memory\/entries\/([^/]+)\/sources$/);
    if (source) {
      if (state.delaySources) await state.delaySources;
      const row = state.entries.find(item => item.id === source[1])!;
      json = { items: [{ id: `source-${row.id}`, kind: "user_run", source_id: "run-28", content_hash: "b".repeat(64), excerpt: "用户原话：基线改成 GAT。", locator: { run_id: "run-28", message_id: "user-message-28" }, source_time: date }], revisions: [{ revision: row.revision, snapshot: row, created_at: date }] };
    }
    const item = pathname.match(/\/memory\/entries\/([^/]+)$/);
    if (item) {
      const row = state.entries.find(value => value.id === item[1])!;
      if (method === "PATCH") {
        const payload = route.request().postDataJSON(); state.edits.push(payload);
        if (state.conflict) { await route.fulfill({ status: 409, json: { detail: "Base revision has changed" } }); return; }
        row.content = payload.content; row.revision++; json = row;
      } else json = row;
    }
    const action = pathname.match(/\/memory\/entries\/([^/]+)\/(confirm|reject|pin|unpin|archive|forget|restore)$/);
    if (action) {
      const row = state.entries.find(value => value.id === action[1])!, payload = route.request().postDataJSON();
      state.actions.push({ id: row.id, action: action[2], payload });
      if (action[2] === "pin") row.pinned = true;
      else if (action[2] === "unpin") row.pinned = false;
      else row.status = ({ confirm: "active", reject: "rejected", archive: "archived", forget: "forgotten", restore: "active" } as const)[action[2] as "confirm"];
      if (action[2] === "confirm" && row.supersedes_id) state.entries.find(value => value.id === row.supersedes_id)!.status = "superseded";
      row.revision++; json = row;
    }
    await route.fulfill({ json });
  });
  await page.goto("/draft?project_id=p1");
  await page.getByRole("button", { name: "工作笔记与历史", exact: true }).click();
  await expect(page.getByRole("tab", { name: "有效记忆", exact: true })).toHaveAttribute("aria-selected", "true");
  return state;
}

test("pending corrections show evidence and old/new values before explicit confirmation", async ({ page }) => {
  const state = await setup(page, [entry("baseline", "基线使用 GCN", { pinned: true }), entry("correction", "基线使用 GAT", { status: "pending", supersedes_id: "baseline", metadata: { correction_quote: "基线改成 GAT。", target_revision: 1 } })]);
  const panel = page.getByLabel("长期记忆管理", { exact: true });
  await expect(panel).toContainText("基线使用 GCN");
  await expect(panel).not.toContainText("基线使用 GAT");
  await page.getByRole("tab", { name: "待确认", exact: true }).click();
  await expect(panel).toContainText("确认前不作为事实使用");
  await page.getByRole("button", { name: "来源与修订", exact: true }).click();
  await expect(page.getByLabel("记忆来源详情")).toContainText("旧值 · v1 · 人工固定");
  await expect(page.getByLabel("记忆来源详情")).toContainText("基线使用 GCN");
  await expect(page.getByLabel("记忆来源详情")).toContainText("新值 · 待确认");
  await expect(page.getByLabel("记忆来源详情")).toContainText("user-message-28");
  await expect(page.getByLabel("记忆来源详情")).not.toContainText("[object Object]");
  await expect(panel).toContainText("更正依据：基线改成 GAT。");
  await page.getByRole("button", { name: "确认记忆", exact: true }).click();
  await expect.poll(() => state.actions.length).toBe(1);
  expect(state.actions[0]).toMatchObject({ id: "correction", action: "confirm", payload: { base_revision: 1 } });
  expect(state.actions[0].payload.idempotency_key).toBeTruthy();
  await page.getByRole("tab", { name: "有效记忆", exact: true }).click();
  await expect(panel).toContainText("基线使用 GAT");
  await expect(panel).not.toContainText("基线使用 GCN");
});

test("forget stops display in active memory and restore requires an explicit action", async ({ page }) => {
  const state = await setup(page, [entry("budget", "实验最多使用一张显卡")]);
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "遗忘", exact: true }).click();
  await expect(page.getByLabel("长期记忆管理")).not.toContainText("实验最多使用一张显卡");
  await expect(page.getByText("已停止长期召回", { exact: false })).toBeVisible();
  await page.getByRole("tab", { name: "已失效／遗忘", exact: true }).click();
  await expect(page.getByLabel("长期记忆管理")).toContainText("已遗忘");
  await page.getByRole("button", { name: "显式恢复", exact: true }).click();
  await expect.poll(() => state.actions.map(value => value.action)).toEqual(["forget", "restore"]);
  await page.getByRole("tab", { name: "有效记忆", exact: true }).click();
  await expect(page.getByLabel("长期记忆管理")).toContainText("实验最多使用一张显卡");
});

test("409 and asynchronous refresh preserve manual text and its base revision", async ({ page }) => {
  const state = await setup(page, [entry("constraint", "原有约束")]);
  await page.getByRole("button", { name: "编辑记忆", exact: true }).click();
  await page.getByLabel("记忆内容", { exact: true }).fill("尚未保存的研究约束");
  state.entries[0].revision = 2; state.entries[0].content = "另一个会话已修改";
  await page.getByRole("button", { name: "刷新记忆", exact: true }).click();
  await expect(page.getByLabel("记忆内容", { exact: true })).toHaveValue("尚未保存的研究约束");
  state.conflict = true;
  await page.getByRole("button", { name: "保存记忆", exact: true }).click();
  await expect(page.getByLabel("长期记忆管理").getByRole("alert")).toContainText("记忆版本冲突，编辑内容已保留");
  expect(state.edits[0].base_revision).toBe(1);
  await expect(page.getByLabel("记忆内容", { exact: true })).toHaveValue("尚未保存的研究约束");
  await page.getByRole("tab", { name: "自由笔记与历史", exact: true }).click();
  await expect(page.getByLabel("记忆内容", { exact: true })).toHaveValue("尚未保存的研究约束");
});

test("manual global preference is explicit and carries an exact source without actor identity", async ({ page }) => {
  const state = await setup(page, []);
  await page.getByRole("button", { name: "新增记忆", exact: true }).click();
  await page.getByLabel("记忆类型", { exact: true }).selectOption("preference");
  await page.getByLabel("记忆内容", { exact: true }).fill("所有项目都优先使用中文回答");
  await page.getByLabel("明确作为跨项目偏好", { exact: true }).check();
  await page.getByRole("button", { name: "保存记忆", exact: true }).click();
  await expect.poll(() => state.edits.length).toBe(1);
  expect(state.edits[0]).toMatchObject({ scope: "global", global_explicit: true, base_revision: 0, source: { kind: "manual", excerpt: "所有项目都优先使用中文回答" } });
  expect(state.edits[0]).not.toHaveProperty("user_id");
  await expect(page.getByLabel("长期记忆管理")).toContainText("跨项目偏好");
});

test("project switches reject stale source responses and retain navigation dirty protection", async ({ page }) => {
  const state = await setup(page, [entry("p1-private", "甲项目约束"), entry("p2-private", "乙项目约束", { project_id: "p2" })]);
  let release!: () => void; state.delaySources = new Promise(resolve => { release = resolve; });
  await page.getByRole("button", { name: "来源与修订", exact: true }).click();
  await page.getByLabel("论文项目", { exact: true }).selectOption("p2");
  await expect(page.getByLabel("长期记忆管理")).toContainText("乙项目约束");
  release();
  await expect(page.getByLabel("记忆来源详情")).toHaveCount(0);
  await expect(page.getByLabel("长期记忆管理")).not.toContainText("甲项目约束");
  await page.getByRole("button", { name: "编辑记忆", exact: true }).click();
  await page.getByLabel("记忆内容", { exact: true }).fill("乙项目未保存约束");
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByLabel("论文项目", { exact: true }).selectOption("p1");
  await expect(page.getByLabel("论文项目", { exact: true })).toHaveValue("p2");
  await expect(page.getByLabel("记忆内容", { exact: true })).toHaveValue("乙项目未保存约束");
});

test("sync diagnostics show actual pending and degraded state; layout fits three viewport widths", async ({ page }) => {
  await setup(page, [entry("compute", "实验预算为单卡 24GB；先完成可复现基线。", { pinned: true }), entry("language", "论文初稿使用中文，术语保留英文。", { kind: "preference" })]);
  const panel = page.getByLabel("长期记忆管理");
  await expect(panel).toContainText("提取待同步 · 召回已降级");
  await page.getByText("记忆同步诊断", { exact: true }).click();
  await expect(panel).toContainText("1 / 0"); await expect(panel).toContainText("2 / 0");
  const output = path.resolve(process.cwd(), "../.taste-skill/phase26"); await mkdir(output, { recursive: true });
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByLabel("写作辅助面板").evaluate(node => { node.scrollTop = 0; });
    await page.screenshot({ path: path.join(output, `${width}.png`), fullPage: true });
    const overflow = await panel.evaluate(node => node.scrollWidth > node.clientWidth + 1);
    expect(overflow).toBe(false);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByLabel("写作辅助面板").evaluate(node => { node.scrollTop = 0; });
  const html = await page.evaluate(() => {
    const css = [...document.styleSheets].map(sheet => { try { return [...sheet.cssRules].map(rule => rule.cssText).join("\n"); } catch { return ""; } }).join("\n");
    const clone = document.documentElement.cloneNode(true) as HTMLElement;
    clone.querySelectorAll("script,link").forEach(node => node.remove());
    clone.querySelector("head")?.insertAdjacentHTML("beforeend", `<style>${css}</style>`);
    return `<!doctype html>${clone.outerHTML}`;
  });
  await writeFile(path.join(output, "preview.html"), html, "utf8");
  const standalone = await page.evaluate(() => {
    const css = [...document.styleSheets].map(sheet => { try { return [...sheet.cssRules].map(rule => rule.cssText).join("\n"); } catch { return ""; } }).join("\n");
    const panel = document.querySelector('[aria-label="长期记忆管理"]')!;
    return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>论文助手长期记忆面板</title><style>${css}</style></head><body><main style="max-width:420px;padding:16px;margin:0 auto;background:white"><h1 style="font-size:18px;font-weight:600">论文助手 · 项目长期记忆</h1>${panel.outerHTML}</main></body></html>`;
  });
  const font = await readFile(path.resolve(process.cwd(), "public/fonts/geist-latin.woff2"));
  await writeFile(path.join(output, "memory-preview.html"), standalone.replace(/url\(["']?\/fonts\/geist-latin\.woff2["']?\)/g, `url(data:font/woff2;base64,${font.toString("base64")})`), "utf8");
});

async function governedProfile(page: Page) {
  const state = { revision: 6, id: "profile-v6", direction: "图表示学习", writes: [] as Record<string, unknown>[], conflict: false, pending: false, confirmations: [] as Record<string, unknown>[], suggestions: [] as { id: string; field: string; value: string[]; scope: string }[] };
  await page.route("**/api/v2/**", async route => {
    const pathname = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (pathname.endsWith("/auth/me")) json = { id: "u", username: "memory-reviewer" };
    if (pathname === "/api/v2/profile/suggestions") json = { suggestions: state.suggestions };
    if (pathname === "/api/v2/profile/suggestions/s1/apply") json = { status: "pending_confirmation", memory_entry: entry("pending-profile", JSON.stringify({ profile: { directions: ["新的显式研究偏好"], methods: [], datasets: [], constraints: "" } }), { kind: "preference", status: "pending" }) };
    if (pathname === "/api/v2/profile") {
      if (route.request().method() === "PUT") {
        const payload = route.request().postDataJSON(); state.writes.push(payload);
        if (state.conflict) { await route.fulfill({ status: 409, json: { detail: "Profile revision changed" } }); return; }
        if (state.pending) json = { status: "pending_confirmation", memory_entry: entry("pending-profile", "proposed profile", { scope: "global", kind: "preference", status: "pending", revision: 1 }) };
        else { state.direction = payload.profile.directions.join(", "); state.revision++; state.id = `profile-v${state.revision}`; json = { status: "saved", revision: state.revision, entry_id: state.id }; }
      } else json = { global_profile: { directions: [state.direction], methods: [], datasets: [], constraints: "" }, thread_profile: { directions: [state.direction], methods: [], datasets: [], constraints: "" }, suggestions: [], memory_meta: { global: { entry_id: state.id, revision: state.revision, mode: "on" }, thread: { entry_id: state.id, revision: state.revision, mode: "on" } } };
    }
    if (pathname === "/api/v2/memory/entries/pending-profile/confirm") {
      state.confirmations.push(route.request().postDataJSON()); state.direction = "新的显式研究偏好";
      json = entry("pending-profile", "profile", { revision: 2, kind: "preference", scope: "global" });
    }
    await route.fulfill({ json });
  });
  await page.goto("/profile");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("图表示学习");
  return state;
}

test("profile saves carry authoritative entry identity, revision, and stable request identity", async ({ page }) => {
  const state = await governedProfile(page);
  await page.getByLabel("研究方向", { exact: true }).fill("有监督图学习");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect(page.getByRole("status")).toHaveText("已保存");
  expect(state.writes[0]).toMatchObject({ base_revision: 6, base_entry_id: "profile-v6" });
  expect(state.writes[0].idempotency_key).toBeTruthy();
  await page.getByLabel("研究方向", { exact: true }).fill("自监督图学习");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect.poll(() => state.writes.length).toBe(2);
  expect(state.writes[1]).toMatchObject({ base_revision: 7, base_entry_id: "profile-v7" });
});

test("profile version conflicts retain unsaved input and retries use the same idempotency key", async ({ page }) => {
  const state = await governedProfile(page); state.conflict = true;
  await page.getByLabel("研究方向", { exact: true }).fill("我的未保存画像偏好");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "画像版本冲突" })).toBeVisible();
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("我的未保存画像偏好");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect.poll(() => state.writes.length).toBe(2);
  expect(state.writes[1].idempotency_key).toBe(state.writes[0].idempotency_key);
  expect(state.writes[1].base_revision).toBe(6);
});

test("pending profile changes remain separate from confirmed preferences until explicit acceptance", async ({ page }) => {
  const state = await governedProfile(page); state.pending = true;
  await page.getByLabel("研究方向", { exact: true }).fill("新的显式研究偏好");
  await page.getByRole("button", { name: "保存画像", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("当前有效画像尚未替换");
  expect(state.confirmations).toHaveLength(0);
  await page.getByRole("button", { name: "确认画像修改", exact: true }).click();
  await expect.poll(() => state.confirmations.length).toBe(1);
  expect(state.confirmations[0]).toMatchObject({ base_revision: 1 });
  expect(state.confirmations[0].idempotency_key).toBeTruthy();
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("新的显式研究偏好");
});

test("explicit global preferences remain listed and can be forgotten from the project panel", async ({ page }) => {
  const state = await setup(page, []);
  await page.getByRole("button", { name: "新增记忆", exact: true }).click();
  await page.getByLabel("记忆类型", { exact: true }).selectOption("preference");
  await page.getByLabel("记忆内容", { exact: true }).fill("所有项目优先使用中文");
  await page.getByLabel("记忆事实键", { exact: true }).fill("language");
  await page.getByLabel("明确作为跨项目偏好", { exact: true }).check();
  await page.getByRole("button", { name: "保存记忆", exact: true }).click();
  const panel = page.getByLabel("长期记忆管理", { exact: true });
  await expect(panel).toContainText("所有项目优先使用中文");
  await expect(panel).toContainText("跨项目偏好");
  expect(state.edits[0]).toMatchObject({ scope: "global", global_explicit: true });
  page.on("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "遗忘", exact: true }).click();
  await expect(panel).not.toContainText("所有项目优先使用中文");
  await page.getByRole("tab", { name: "已失效／遗忘", exact: true }).click();
  await expect(panel).toContainText("所有项目优先使用中文");
  await page.getByText("记忆同步诊断", { exact: true }).click();
  await expect(panel).toContainText("event-28");
});

test("applying a conflicting profile suggestion offers explicit confirmation", async ({ page }) => {
  const state = await governedProfile(page);
  state.suggestions = [{ id: "s1", field: "directions", value: ["新的显式研究偏好"], scope: "thread" }];
  await page.goto("/profile?thread_id=thread1");
  await expect(page.getByRole("button", { name: "应用", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "应用", exact: true }).click();
  await expect(page.getByRole("button", { name: "确认画像修改", exact: true })).toBeVisible();
  await expect(page.getByRole("status")).toContainText("当前有效画像尚未替换");
  await expect(page.getByLabel("研究方向", { exact: true })).toHaveValue("新的显式研究偏好");
  expect(state.confirmations).toHaveLength(0);
});

test("failed extraction can be retried from diagnostics with version and idempotency", async ({ page }) => {
  const state = await setup(page, []);
  state.sourceJobs = [{ id: "sjob", status: "failed", attempts: 5, error: "Extractor unavailable", source_event_id: "run:r1:user" }];
  await page.getByRole("button", { name: "刷新记忆", exact: true }).click();
  await page.getByText("后台更新任务诊断", { exact: true }).click();
  await expect(page.getByText("Extractor unavailable", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "重试记忆整理", exact: true }).click();
  await expect.poll(() => state.sourceRetries.length).toBe(1);
  expect(state.sourceRetries[0]).toMatchObject({ base_revision: 5 });
  expect(state.sourceRetries[0].idempotency_key).toBeTruthy();
  await expect(page.getByRole("button", { name: "重试记忆整理", exact: true })).toHaveCount(0);
});
