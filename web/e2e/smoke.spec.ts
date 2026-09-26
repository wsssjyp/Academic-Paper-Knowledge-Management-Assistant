import { expect, test } from "@playwright/test";

test("renders the paper assistant workspace", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("论文助手 v2")).toBeVisible();
  await expect(page.getByRole("link", { name: "论文库" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Agent" })).toBeVisible();
});
