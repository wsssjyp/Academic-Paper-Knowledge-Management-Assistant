import { expect, test } from "@playwright/test";

test("renders the paper assistant workspace", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("论文助手")).toBeVisible();
  await expect(page.getByRole("navigation").getByRole("link", { name: "论文库", exact: true })).toBeVisible();
  await expect(page.getByRole("navigation").getByRole("link", { name: "研究对话" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "研究总览" })).toBeVisible();
});
