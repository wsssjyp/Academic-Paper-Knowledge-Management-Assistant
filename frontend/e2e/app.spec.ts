import { expect, test } from '@playwright/test'

test('renders paper library and graph workspace', async ({ page }) => {
  await page.goto('/')

  await expect(page.getByRole('heading', { name: '论文库' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '论文详情' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '知识图谱' })).toBeVisible()
})

test('switches between graph and recommendation tabs', async ({ page }) => {
  await page.goto('/')

  await page.getByRole('tab', { name: '实验建议' }).click()
  await expect(page.getByRole('heading', { name: '实验建议' })).toBeVisible()

  await page.getByRole('tab', { name: '知识图谱' }).click()
  await expect(page.getByRole('heading', { name: '知识图谱' })).toBeVisible()
})
