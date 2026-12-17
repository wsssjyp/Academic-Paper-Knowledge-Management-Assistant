import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge" });
async function setup(page: Page, stopped = false) {
  const writes: Array<{ path: string; body: Record<string, unknown> }> = [];
  const model = { model: "fixture-model", context_window: 100000, max_output_tokens: 16000, input_budget: 86808, source: "server_config" };
  const run = { id: "r1", thread_id: "t1", status: stopped ? "failed" : "completed", done: !stopped, delivered: !stopped, input: { execution_policy: { version: "model-budget-v1", models: { answer: model } } }, state: { budget_state: { tokens: 20496, iterations: 3, tool_calls: 4, cost: null }, ...(stopped ? { error_detail: { version: 1, code: "tokens_budget_exhausted", message: "Token预算上限", next_action: "stop", budget: { dimension: "tokens", used: 20496, limit: 20000 } } } : {}) }, error: stopped ? "Token预算上限" : null };
  await page.route("**/api/v2/**", async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (req.method() === "POST" && /\/runs(?:\/|$)/.test(path)) writes.push({ path, body: req.postDataJSON() ?? {} });
    let body: unknown = [];
    if (path === "/api/v2/sandbox" || path === "/api/v2/sandbox/prepare") body = { status: "disabled" };
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "researcher" };
    if (path === "/api/v2/threads") body = [{ id: "t1", title: "研究会话", project_id: "p1", metadata: {} }];
    if (path === "/api/v2/workspaces") body = [{ id: "p1", name: "研究项目" }];
    if (path.endsWith("/messages")) body = { messages: [], next_cursor: null, checkpoint_id: "cp1" };
    if (path.endsWith("/state")) body = { checkpoint_id: "cp1", active_run: stopped ? run : null, delivery: [], queue: [], interrupts: [] };
    if (path.endsWith("/runs") && req.method() === "POST" || path.endsWith("/retry")) body = run;
    if (path.endsWith("/settings/models")) body = { base_url: "https://fixture.invalid", profiles: { default: { model: "fixture-model", configured: true, capabilities: model }, writing: { model: "unknown-model", configured: true, configuration_error: "无法取得模型窗口" } } };
    await route.fulfill({ json: body });
  });
  return writes;
}

test("optional caps are sent only when supplied, with minute conversion", async ({ page }) => {
  const writes = await setup(page);
  await page.goto("/chat");
  await page.getByLabel("研究消息").fill("只回答概念问题");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => writes.filter(item => item.path.endsWith("/runs")).length).toBe(1);
  expect(writes[0].body).not.toHaveProperty("budget");
  await page.getByText("高级设置", { exact: true }).click();
  await page.getByLabel("累计Token上限", { exact: true }).fill("500000");
  await page.getByLabel("活跃执行上限（分钟）", { exact: true }).fill("12");
  await page.getByLabel("研究消息").fill("再解释一个概念");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => writes.filter(item => item.path.endsWith("/runs")).length).toBe(2);
  expect(writes[1].body.budget).toEqual({ max_tokens: 500000, max_time_ms: 720000 });
});

test("budget stop survives reload and needs an explicit raised cap bound to checkpoint", async ({ page }) => {
  const writes = await setup(page, true);
  await page.goto("/chat");
  await expect(page.getByLabel("任务预算")).toContainText("20,496 Token");
  await expect(page.getByLabel("任务预算")).toContainText("费用 未知");
  await expect(page.getByRole("button", { name: "重试", exact: true })).toHaveCount(0);
  await page.reload();
  expect(writes).toHaveLength(0);
  const continueButton = page.getByRole("button", { name: "提高上限并继续" });
  await page.getByLabel("新的累计Token上限").fill("20000");
  await expect(continueButton).toBeDisabled();
  await page.getByLabel("新的累计Token上限").fill("500000");
  await expect(continueButton).toBeEnabled();
  await page.screenshot({ path: test.info().outputPath("budget-desktop.png"), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(continueButton).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("budget-mobile.png"), fullPage: true });
  await continueButton.click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ path: "/api/v2/runs/r1/retry", body: { checkpoint_id: "cp1", budget: { max_tokens: 500000 } } });
});

test("model settings show capability source and unknown windows honestly", async ({ page }) => {
  await setup(page);
  await page.goto("/settings");
  await expect(page.getByText(/上下文窗口 100,000 Token/)).toBeVisible();
  await expect(page.getByText(/来源：server_config/)).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "无法取得模型窗口" })).toBeVisible();
});
