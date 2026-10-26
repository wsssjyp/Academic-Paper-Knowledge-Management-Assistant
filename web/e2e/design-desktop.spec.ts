import { expect, test, type Page } from "@playwright/test";

test.use({ channel: "msedge", viewport: { width: 1440, height: 900 } });
const papers = [
  { paper_id: "p1", title: "Attention Is All You Need", authors: ["Ashish Vaswani"], year: 2017, status: "indexed", tags: { directions: ["机器翻译"] } },
  { paper_id: "p2", title: "Deep Residual Learning for Image Recognition", authors: ["Kaiming He"], year: 2016, status: "indexed", tags: { directions: ["图像识别"] } },
];
async function setup(page: Page) {
  const calls: string[] = [];
  await page.route("**/api/v2/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (request.method() !== "GET") calls.push(path);
    let body: unknown = [];
    if (path.endsWith("/auth/me")) body = { id: "u1", username: "researcher", display_name: "研究者" };
    if (path.endsWith("/health")) body = { status: "ok", dependencies: { postgres: "ok", redis: "ok", qdrant: "ok" } };
    if (path === "/api/v2/papers") body = papers;
    if (path === "/api/v2/workspaces") body = [{ id: "project1", name: "方法比较研究" }];
    if (path.endsWith("/settings/models")) body = { base_url: "https://api.example.test/v1", profiles: { main: { model: "research-model", configured: true }, writer: { model: "writing-model", configured: false } } };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  return calls;
}

test("desktop navigation stays visible and overview links open the research tools", async ({ page }) => {
  await setup(page);
  for (const width of [1440, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await expect(page.getByRole("navigation", { name: "主导航" }).getByRole("link")).toHaveCount(7);
    for (const link of await page.getByRole("navigation").getByRole("link").all()) await expect(link).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await expect(page.getByText("已连接", { exact: true })).toHaveCount(3);
  await page.getByRole("link", { name: "打开论文库", exact: true }).click();
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.getByRole("navigation").getByRole("link", { name: "论文库" })).toHaveAttribute("aria-current", "page");
});

test("paper search filters titles, authors and directions without changing the library", async ({ page }) => {
  const calls = await setup(page);
  await page.goto("/library");
  await expect(page.getByRole("row")).toHaveCount(3);
  const search = page.getByRole("searchbox", { name: "搜索论文" });
  for (const query of ["ATTENTION", "Vaswani", "机器翻译"]) {
    await search.fill(query);
    await expect(page.getByRole("link", { name: papers[0].title })).toBeVisible();
    await expect(page.getByRole("link", { name: papers[1].title })).toHaveCount(0);
    await expect(page.getByText("1 / 2 篇论文", { exact: true })).toBeVisible();
  }
  await search.fill("不存在的研究方向");
  await expect(page.getByRole("heading", { name: "没有找到匹配的论文" })).toBeVisible();
  await page.getByRole("button", { name: "清除搜索" }).click();
  await expect(page.getByRole("row")).toHaveCount(3);
  expect(calls).toHaveLength(0);
  await page.screenshot({ path: "test-results/design-library-desktop.png", fullPage: true });
});

test("research suggestions prefill the composer and never send a task", async ({ page }) => {
  const calls = await setup(page);
  await page.goto("/chat");
  await page.getByRole("button", { name: "根据项目材料，拟定一份实验方案" }).click();
  await expect(page.getByRole("textbox", { name: "研究消息" })).toHaveValue("根据项目材料，拟定一份实验方案");
  await expect(page.getByRole("button", { name: "发送", exact: true })).toBeDisabled();
  expect(calls.filter((path) => /\/runs$/.test(path))).toHaveLength(0);
  await page.screenshot({ path: "test-results/design-chat-desktop.png", fullPage: true });
});

test("library failures preserve the frame and display a recoverable error", async ({ page }) => {
  await setup(page);
  await page.route("**/api/v2/papers", (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "索引服务暂不可用" }) }));
  await page.goto("/library");
  await expect(page.getByRole("heading", { name: "论文暂时无法加载" })).toBeVisible();
  await expect(page.getByRole("button", { name: "刷新", exact: true })).toBeEnabled();
  await expect(page.getByText("收下你的第一篇论文")).toHaveCount(0);
});

test("model tests show pending state and keep unconfigured roles disabled", async ({ page }) => {
  await setup(page);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/v2/settings/models/test", async (route) => {
    await gate;
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, model: "research-model", response: "连接正常" }) });
  });
  await page.goto("/settings");
  const buttons = page.getByRole("button", { name: "测试连通性", exact: true });
  await expect(buttons).toHaveCount(2);
  await expect(buttons.nth(1)).toBeDisabled();
  await buttons.first().click();
  await expect(page.getByRole("button", { name: "正在测试…" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "刷新配置" })).toBeDisabled();
  release();
  await expect(page.getByRole("status")).toContainText("连接正常");
  await expect(page.getByRole("button", { name: "测试连通性", exact: true }).first()).toBeEnabled();
  await page.screenshot({ path: "test-results/design-settings-desktop.png", fullPage: true });
});
