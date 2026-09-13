import { expect, test } from '@playwright/test'

const paper = {
  paper_id: '1706.03762',
  title: 'Attention Is All You Need',
  authors: ['Ashish Vaswani'],
  year: 2017,
  abstract: 'A sequence transduction architecture based only on attention.',
  arxiv_id: '1706.03762',
  filename: 'attention.pdf',
  tags: {
    raw_keywords: ['attention', 'transformer'],
    directions: ['Natural Language Processing'],
    proposed_methods: ['Transformer'],
    compared_methods: ['LSTM baseline'],
    datasets: ['WMT14'],
    innovations: ['Parallel attention training'],
    result_summaries: ['WMT14 | BLEU | 28.4'],
    results: [
      { dataset: 'WMT14', metric_name: 'BLEU', value: '28.4' },
    ],
    method_improvements: [],
  },
}

const subgraph = {
  paper: {
    paper_id: paper.paper_id,
    title: paper.title,
    authors: paper.authors,
    year: paper.year,
    abstract: paper.abstract,
    arxiv_id: paper.arxiv_id,
    filename: paper.filename,
    raw_keywords: paper.tags.raw_keywords,
    directions: paper.tags.directions,
    proposed_methods: paper.tags.proposed_methods,
    compared_methods: paper.tags.compared_methods,
    innovations: paper.tags.innovations,
    datasets: paper.tags.datasets,
    result_summaries: paper.tags.result_summaries,
    method_improvements: paper.tags.method_improvements,
  },
  edges: [
    {
      type: 'BELONGS_TO',
      target: { name: 'Natural Language Processing' },
    },
    {
      type: 'PROPOSES',
      target: { name: 'Transformer', paper_count: 12 },
    },
    {
      type: 'COMPARES_WITH',
      target: { name: 'LSTM baseline', paper_count: 7 },
    },
  ],
}

test.beforeEach(async ({ page }) => {
  await page.route('**/api/health', async (route) => {
    await route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ status: 'ok' }),
    })
  })
  await page.route('**/api/papers', async (route) => {
    await route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify([paper]),
    })
  })
  await page.route('**/api/graph/subgraph/**', async (route) => {
    await route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify(subgraph),
    })
  })
})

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

test('renders graph v2 details and method reference counts', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: /Attention Is All You Need/ }).click()

  const detailPanel = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: '论文详情' }) })
  const graphPanel = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: '知识图谱' }) })

  await expect(detailPanel.getByText('LSTM baseline')).toBeVisible()
  await expect(detailPanel.getByText('Parallel attention training')).toBeVisible()
  await expect(detailPanel.getByText('WMT14 | BLEU | 28.4')).toBeVisible()
  await expect(graphPanel.getByText('引用 12 篇')).toBeVisible()

  for (const relation of [
    'EVALUATED_ON',
    'HAS_INNOVATION',
    'ACHIEVES',
    'ON_DATASET',
  ]) {
    await expect(graphPanel.getByText(relation)).toHaveCount(0)
  }
})
