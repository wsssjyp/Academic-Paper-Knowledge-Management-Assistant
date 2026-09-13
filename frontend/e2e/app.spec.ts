import { expect, test } from '@playwright/test'
import type { Page, Route } from '@playwright/test'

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
    results: [{ dataset: 'WMT14', metric_name: 'BLEU', value: '28.4' }],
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

const source = {
  paper_id: paper.paper_id,
  title: paper.title,
  abstract: paper.abstract,
  rank: 1,
  score: 0.9234,
  graph_context_available: true,
  retrieval_context: {
    directions: ['Natural Language Processing'],
    proposed_methods: ['Transformer'],
  },
  context: {
    datasets: ['WMT14'],
  },
}

const report = {
  summary: '围绕高效注意力机制设计对照实验。',
  experiments: [
    {
      title: '稀疏注意力对照实验',
      objective: '验证稀疏注意力对长序列推理开销的影响。',
      rationale: '现有 Transformer 在长序列上计算成本较高。',
      related_papers: [paper.paper_id],
      methods: ['Transformer', 'Sparse Attention'],
      datasets: ['WMT14'],
      evaluation: '比较 BLEU、吞吐量与显存占用。',
    },
  ],
  risks: ['长序列数据分布可能与预训练语料不一致。'],
  next_steps: ['先建立强基线，再逐步增加稀疏度。'],
}

function thread(
  id: string,
  title: string,
  summary = '',
  updatedAt = '2026-09-13T08:00:00Z',
) {
  return {
    id,
    title,
    summary,
    summary_updated_at: null,
    thread_profile: {},
    created_at: '2026-09-13T08:00:00Z',
    updated_at: updatedAt,
  }
}

function message(
  id: string,
  threadId: string,
  role: 'user' | 'assistant',
  content: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    thread_id: threadId,
    role,
    content,
    status: 'completed',
    report: role === 'assistant' ? report : null,
    sources: role === 'assistant' ? [source] : [],
    memory: null,
    rewritten_query: null,
    error: null,
    reply_to_message_id: null,
    created_at: '2026-09-13T08:00:00Z',
    ...overrides,
  }
}

function defaultProfile() {
  return {
    id: 'default',
    user_id: null,
    research_directions: ['自然语言处理'],
    resources: ['单卡 GPU'],
    data_constraints: ['公开英文数据'],
    method_preferences: ['注意力机制'],
    fixed_papers: [paper.paper_id],
    custom_fields: {},
    field_sources: {},
    updated_at: '2026-09-13T08:00:00Z',
  }
}

async function fulfillJson(route: Route, body: unknown, status = 200) {
  await route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
}

async function setupApiMocks(
  page: Page,
  options: {
    failFirstMessage?: boolean
    abortFirstMessage?: boolean
    messageDelayMs?: number
  } = {},
) {
  const state = {
    threads: [
      thread('thread-1', 'Transformer 实验', '关注长序列效率'),
      thread('thread-2', '多模态方向', '关注跨模态对齐'),
    ],
    messages: {
      'thread-1': [] as Array<ReturnType<typeof message>>,
      'thread-2': [
        message('thread-2-user-1', 'thread-2', 'user', '第二轮思考'),
      ] as Array<ReturnType<typeof message>>,
    } as Record<string, Array<ReturnType<typeof message>>>,
    profile: defaultProfile(),
    suggestions: [
      {
        id: 'suggestion-1',
        field_key: 'research_directions',
        value: ['高效 Transformer'],
        source_thread_id: 'thread-1',
        source_message_id: 'assistant-1',
        status: 'pending',
        created_at: '2026-09-13T08:00:00Z',
      },
      {
        id: 'suggestion-2',
        field_key: 'resources',
        value: ['A100 80GB'],
        source_thread_id: 'thread-2',
        source_message_id: 'assistant-2',
        status: 'pending',
        created_at: '2026-09-13T08:00:00Z',
      },
    ],
    failNextMessage: Boolean(options.failFirstMessage),
    abortNextMessage: Boolean(options.abortFirstMessage),
    nextThreadId: 3,
    nextMessageId: 10,
  }

  await page.route('**/api/health', (route) =>
    fulfillJson(route, { status: 'ok' }),
  )
  await page.route(/\/api\/papers$/, (route) => fulfillJson(route, [paper]))
  await page.route('**/api/graph/subgraph/**', (route) =>
    fulfillJson(route, subgraph),
  )

  await page.route(/\/api\/recommendation-threads$/, async (route) => {
    if (route.request().method() === 'GET') {
      await fulfillJson(route, state.threads)
      return
    }

    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON() as { title?: string }
      const id = `thread-${state.nextThreadId}`
      state.nextThreadId += 1
      const created = thread(id, body.title?.trim() || '新会话')
      state.threads = [created, ...state.threads]
      state.messages[id] = []
      await fulfillJson(route, created)
      return
    }

    await fulfillJson(route, { detail: 'method not allowed' }, 405)
  })

  await page.route(
    /\/api\/recommendation-threads\/([^/]+)$/,
    async (route) => {
      const match = route.request().url().match(
        /\/api\/recommendation-threads\/([^/]+)$/,
      )
      const threadId = decodeURIComponent(match?.[1] ?? '')
      const currentThread = state.threads.find((item) => item.id === threadId)

      if (!currentThread) {
        await fulfillJson(route, { detail: 'thread not found' }, 404)
        return
      }

      if (route.request().method() === 'GET') {
        await fulfillJson(route, {
          thread: currentThread,
          messages: state.messages[threadId] ?? [],
        })
        return
      }

      if (route.request().method() === 'PATCH') {
        const body = route.request().postDataJSON() as { title: string }
        currentThread.title = body.title
        currentThread.updated_at = '2026-09-13T09:00:00Z'
        await fulfillJson(route, currentThread)
        return
      }

      if (route.request().method() === 'DELETE') {
        state.threads = state.threads.filter((item) => item.id !== threadId)
        delete state.messages[threadId]
        await route.fulfill({ status: 204 })
        return
      }

      await fulfillJson(route, { detail: 'method not allowed' }, 405)
    },
  )

  await page.route(
    /\/api\/recommendation-threads\/([^/]+)\/messages$/,
    async (route) => {
      const match = route.request().url().match(
        /\/api\/recommendation-threads\/([^/]+)\/messages$/,
      )
      const threadId = decodeURIComponent(match?.[1] ?? '')
      const currentThread = state.threads.find((item) => item.id === threadId)
      if (!currentThread || route.request().method() !== 'POST') {
        await fulfillJson(route, { detail: 'thread not found' }, 404)
        return
      }

      if (options.messageDelayMs) {
        await new Promise((resolve) =>
          setTimeout(resolve, options.messageDelayMs),
        )
      }

      if (state.abortNextMessage) {
        state.abortNextMessage = false
        await route.abort('failed')
        return
      }

      const body = route.request().postDataJSON() as {
        content?: string
        top_k?: number
        retry_message_id?: string
      }
      const messages = state.messages[threadId] ?? []
      let userMessage =
        body.retry_message_id
          ? messages.find((item) => item.id === body.retry_message_id)
          : undefined

      if (userMessage) {
        userMessage = {
          ...userMessage,
          status: 'completed',
          error: null,
        }
      } else {
        const id = `message-${state.nextMessageId}`
        state.nextMessageId += 1
        userMessage = message(
          id,
          threadId,
          'user',
          body.content?.trim() || '',
        )
      }

      if (state.failNextMessage) {
        state.failNextMessage = false
        userMessage = {
          ...userMessage,
          status: 'failed',
          error: '模型服务暂时不可用',
        }
        state.messages[threadId] = [
          ...messages.filter((item) => item.id !== userMessage?.id),
          userMessage,
        ]
        await fulfillJson(route, {
          thread: currentThread,
          user_message: userMessage,
          assistant_message: null,
          sources: [],
          report: null,
          memory: null,
          error: '模型服务暂时不可用',
        })
        return
      }

      const assistantMessage = message(
        `assistant-${state.nextMessageId}`,
        threadId,
        'assistant',
        body.retry_message_id
          ? '重试成功：建议先建立注意力效率基线。'
          : '建议从稀疏注意力对照实验开始。',
      )
      state.messages[threadId] = [
        ...messages.filter((item) => item.id !== userMessage?.id),
        userMessage,
        assistantMessage,
      ]
      currentThread.summary = '已生成一轮实验建议'
      currentThread.updated_at = '2026-09-13T09:00:00Z'

      await fulfillJson(route, {
        thread: currentThread,
        user_message: userMessage,
        assistant_message: assistantMessage,
        sources: [source],
        report,
        memory: { summary: currentThread.summary },
        error: null,
      })
    },
  )

  await page.route(/\/api\/research-profile$/, async (route) => {
    if (route.request().method() === 'GET') {
      await fulfillJson(route, state.profile)
      return
    }

    if (route.request().method() === 'PATCH') {
      const body = route.request().postDataJSON() as Record<string, unknown>
      state.profile = {
        ...state.profile,
        ...body,
        updated_at: '2026-09-13T09:00:00Z',
      }
      await fulfillJson(route, state.profile)
      return
    }

    await fulfillJson(route, { detail: 'method not allowed' }, 405)
  })

  await page.route(/\/api\/research-profile\/reset$/, async (route) => {
    state.profile = defaultProfile()
    await fulfillJson(route, state.profile)
  })

  await page.route(
    /\/api\/research-profile\/suggestions$/,
    (route) => fulfillJson(route, state.suggestions),
  )

  await page.route(
    /\/api\/research-profile\/suggestions\/([^/]+)\/(apply|ignore)$/,
    async (route) => {
      const match = route.request().url().match(
        /\/api\/research-profile\/suggestions\/([^/]+)\/(apply|ignore)$/,
      )
      const suggestionId = decodeURIComponent(match?.[1] ?? '')
      const action = match?.[2]
      const suggestion = state.suggestions.find(
        (item) => item.id === suggestionId,
      )

      if (!suggestion) {
        await fulfillJson(route, { detail: 'suggestion not found' }, 404)
        return
      }

      if (action === 'apply') {
        suggestion.status = 'applied'
        if (
          suggestion.field_key === 'research_directions' &&
          Array.isArray(suggestion.value)
        ) {
          state.profile.research_directions = Array.from(
            new Set([
              ...state.profile.research_directions,
              ...(suggestion.value as string[]),
            ]),
          )
        }
        if (
          suggestion.field_key === 'resources' &&
          Array.isArray(suggestion.value)
        ) {
          state.profile.resources = Array.from(
            new Set([
              ...state.profile.resources,
              ...(suggestion.value as string[]),
            ]),
          )
        }
      } else {
        suggestion.status = 'ignored'
      }

      await fulfillJson(route, suggestion)
    },
  )

  return state
}

test('renders paper library and graph v2 details', async ({ page }) => {
  await setupApiMocks(page)
  await page.goto('/')

  await expect(page.getByRole('heading', { name: '论文库' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '论文详情' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '知识图谱' })).toBeVisible()

  await page
    .getByRole('button', { name: /Attention Is All You Need/ })
    .click()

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

test('navigates across all top-level workspaces', async ({ page }) => {
  await setupApiMocks(page)
  await page.goto('/')

  const navigation = page.getByRole('navigation', { name: '工作区导航' })
  await navigation.getByRole('button', { name: '实验建议' }).click()
  await expect(page.getByRole('heading', { name: '实验建议' })).toBeVisible()

  await navigation.getByRole('button', { name: '我的研究' }).click()
  await expect(page.getByRole('heading', { name: '我的研究' })).toBeVisible()
  await expect(page.getByLabel('研究方向')).toBeVisible()

  await navigation.getByRole('button', { name: '论文库' }).click()
  await expect(page.getByRole('heading', { name: '论文库' })).toBeVisible()
})

test('creates, selects, renames and deletes a thread', async ({ page }) => {
  await setupApiMocks(page)
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '实验建议' })
    .click()

  await expect(
    page.getByRole('button', { name: 'Transformer 实验 关注长序列效率' }),
  ).toBeVisible()
  await page.getByRole('button', { name: '创建会话' }).click()
  await expect(
    page.getByRole('button', { name: '新会话 尚无记忆摘要' }),
  ).toBeVisible()

  await page
    .getByRole('button', { name: '多模态方向 关注跨模态对齐' })
    .click()
  await expect(page.getByText('第二轮思考')).toBeVisible()

  await page.getByRole('button', { name: '重命名 多模态方向' }).click()
  await page.getByLabel('会话标题').fill('图谱实验')
  await page.getByRole('button', { name: '确认重命名' }).click()
  await expect(
    page.getByRole('button', { name: '图谱实验 关注跨模态对齐' }),
  ).toBeVisible()

  await page.getByRole('button', { name: '删除 图谱实验' }).click()
  await expect(page.getByText('图谱实验')).toHaveCount(0)
})

test('successful follow-up shows sources and opens the source paper', async ({
  page,
}) => {
  await setupApiMocks(page)
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '实验建议' })
    .click()

  await page.getByLabel('研究问题').fill('继续研究 Transformer')
  await page.getByRole('button', { name: '发送追问' }).click()

  await expect(page.getByText('建议从稀疏注意力对照实验开始。')).toBeVisible()
  const contextPanel = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: '建议上下文' }) })
  await expect(
    contextPanel.getByText('Attention Is All You Need').first(),
  ).toBeVisible()
  await expect(contextPanel.getByText('图谱上下文可用').first()).toBeVisible()
  await expect(contextPanel.getByText('稀疏注意力对照实验')).toBeVisible()

  await contextPanel
    .getByRole('button', { name: '在论文库打开' })
    .first()
    .click()
  await expect(page.getByRole('heading', { name: '知识图谱' })).toBeVisible()
  await expect(
    page
      .locator('section')
      .filter({ has: page.getByRole('heading', { name: '论文详情' }) })
      .getByText('Attention Is All You Need'),
  ).toBeVisible()
})

test('failed follow-up can be retried without duplicating the user message', async ({
  page,
}) => {
  await setupApiMocks(page, { failFirstMessage: true })
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '实验建议' })
    .click()

  await page.getByLabel('研究问题').fill('失败重试问题')
  await page.getByRole('button', { name: '发送追问' }).click()

  await expect(page.getByText('失败', { exact: true })).toBeVisible()
  await expect(
    page.getByRole('article').getByText('模型服务暂时不可用'),
  ).toBeVisible()
  await page.getByRole('button', { name: '重试' }).click()

  await expect(
    page.getByText('重试成功：建议先建立注意力效率基线。'),
  ).toBeVisible()
  await expect(page.getByText('失败重试问题')).toHaveCount(1)
})

test('prevents thread changes while a generation is in flight', async ({
  page,
}) => {
  await setupApiMocks(page, { messageDelayMs: 1_000 })
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '实验建议' })
    .click()

  const otherThread = page.getByRole('button', {
    name: '多模态方向 关注跨模态对齐',
  })
  const createThread = page.getByRole('button', { name: '创建会话' })

  await page.getByLabel('研究问题').fill('生成期间保持当前会话')
  await page.getByRole('button', { name: '发送追问' }).click()

  await expect(otherThread).toBeDisabled()
  await expect(createThread).toBeDisabled()
  await expect(page.getByRole('button', { name: '重命名 Transformer 实验' }))
    .toBeDisabled()
  await expect(page.getByRole('button', { name: '删除 Transformer 实验' }))
    .toBeDisabled()

  await expect(page.getByText('建议从稀疏注意力对照实验开始。')).toBeVisible()
  await expect(otherThread).toBeEnabled()
  await expect(createThread).toBeEnabled()
})

test('retries a fetch-failed optimistic message without duplicating it', async ({
  page,
}) => {
  await setupApiMocks(page, { abortFirstMessage: true })
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '实验建议' })
    .click()

  await page.getByLabel('研究问题').fill('临时失败问题')
  await page.getByRole('button', { name: '发送追问' }).click()

  await expect(page.getByText('失败', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '重试' }).click()

  await expect(page.getByText('建议从稀疏注意力对照实验开始。')).toBeVisible()
  await expect(
    page.locator('article').filter({ hasText: '临时失败问题' }),
  ).toHaveCount(1)
})

test('edits the research profile and applies or ignores suggestions', async ({
  page,
}) => {
  await setupApiMocks(page)
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: '我的研究' })
    .click()

  await page.getByLabel('研究方向').fill('自然语言处理\n高效推理')
  await page.getByRole('button', { name: '添加字段' }).click()
  await page.getByLabel('自定义字段名').fill('实验周期')
  await page.getByLabel('自定义字段值').fill('12 周')
  await page.getByRole('button', { name: '保存画像' }).click()
  await expect(page.getByText('研究画像已保存')).toBeVisible()

  const directionSuggestion = page
    .locator('li')
    .filter({ hasText: 'research_directions' })
  await directionSuggestion.getByRole('button', { name: '应用' }).click()
  await expect(directionSuggestion).toHaveCount(0)

  const resourceSuggestion = page.locator('li').filter({ hasText: 'resources' })
  await resourceSuggestion.getByRole('button', { name: '忽略' }).click()
  await expect(resourceSuggestion).toHaveCount(0)

  await page.getByRole('button', { name: '重置' }).click()
  await expect(page.getByText('研究画像已重置')).toBeVisible()
  await expect(page.getByLabel('研究方向')).toHaveValue('自然语言处理')
})
