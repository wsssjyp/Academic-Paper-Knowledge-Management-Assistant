import { expect, test } from '@playwright/test'
import type { Page, Route } from '@playwright/test'

const conversation = {
  id: 'conversation-1',
  legacy_thread_id: null,
  created_at: '2026-09-18T08:00:00Z',
  updated_at: '2026-09-18T08:00:00Z',
}

const run = {
  id: 'run-1',
  job_id: 'job-1',
  root_turn_id: 'turn-1',
  plan_id: 'plan-1',
  plan_version: 1,
  mode: 'plan_execute',
  status: 'SUCCEEDED',
  failure_code: null,
  control_code: null,
  actor_id: 'local',
  started_at: '2026-09-18T08:00:00Z',
  finished_at: '2026-09-18T08:00:05Z',
  created_at: '2026-09-18T08:00:00Z',
  updated_at: '2026-09-18T08:00:05Z',
}

const plan = {
  id: 'plan-1',
  turn_id: 'turn-1',
  version: 1,
  mode: 'plan_execute',
  status: 'SUCCEEDED',
  summary: '检索论文并生成证据链',
  expected_outcome: '证据支持的实验建议',
  estimated_steps: 1,
  created_at: '2026-09-18T08:00:00Z',
  finished_at: '2026-09-18T08:00:05Z',
}

const step = {
  id: 'step-1',
  plan_id: 'plan-1',
  action_id: 'step-1',
  tool_name: 'qdrant_hybrid_search',
  args_json: { query: 'retrieval', k: 3 },
  status: 'SUCCEEDED',
  dependencies_json: [],
  max_retries: 1,
  expected_output_schema_json: { type: 'object' },
  evidence_refs_json: ['evidence-1'],
  supersedes_step_id: null,
  started_at: '2026-09-18T08:00:00Z',
  finished_at: '2026-09-18T08:00:01Z',
  created_at: '2026-09-18T08:00:00Z',
}

const toolCall = {
  id: 'tool-call-1',
  run_id: 'run-1',
  step_id: 'step-1',
  action_id: 'step-1',
  tool_name: 'qdrant_hybrid_search',
  args_json: { query: 'retrieval', k: 3 },
  arguments_snapshot_json: { query: 'retrieval', k: 3 },
  status: 'SUCCEEDED',
  attempt: 1,
  idempotency_key: 'key-1',
  result_json: { data: {} },
  error_json: null,
  evidence_refs_json: ['evidence-1'],
  approval_id: null,
  actor_id: 'local',
  started_at: '2026-09-18T08:00:00Z',
  finished_at: '2026-09-18T08:00:01Z',
  created_at: '2026-09-18T08:00:00Z',
}

const evidence = {
  id: 'evidence-1',
  run_id: 'run-1',
  step_id: 'step-1',
  tool_call_id: 'tool-call-1',
  source_type: 'vector',
  paper_id: 'paper-1',
  chunk_id: 'paper-1:summary',
  page: null,
  excerpt: 'Retrieval evidence excerpt.',
  score: 0.8,
  graph_path: null,
  content_hash: 'hash-1',
  seq: 1,
  created_at: '2026-09-18T08:00:01Z',
}

const answer = {
  run_id: 'run-1',
  status: 'succeeded',
  mode: 'plan_execute',
  answer: '基于证据的实验建议。',
  claims: [
    {
      claim_id: 'claim-1',
      claim: '检索证据支持该建议。',
      evidence_ids: ['evidence-1'],
      confidence: 0.8,
    },
  ],
  citations: [{ evidence_id: 'evidence-1' }],
  suggested_actions: [],
  memory_changes_refs: [],
  usage: { tokens: 10, cost: 0, elapsed_ms: 100 },
}

const successDetail = {
  run,
  conversation,
  job: {
    id: 'job-1',
    conversation_id: 'conversation-1',
    root_turn_id: 'turn-1',
    status: 'SUCCEEDED',
    created_at: '2026-09-18T08:00:00Z',
    updated_at: '2026-09-18T08:00:05Z',
  },
  plan,
  steps: [step],
  tool_calls: [toolCall],
  approvals: [],
  evidence: [evidence],
  answer,
  latest_event_seq: 3,
}

const approval = {
  id: 'approval-1',
  run_id: 'run-1',
  tool_call_id: 'tool-call-1',
  status: 'pending',
  requested_at: '2026-09-18T08:00:02Z',
  decided_at: null,
  actor_id: 'local',
  decision_reason: null,
}

const waitingDetail = {
  ...successDetail,
  run: {
    ...run,
    status: 'WAITING_APPROVAL',
    finished_at: null,
  },
  approvals: [approval],
  answer: null,
}

async function fulfillJson(route: Route, body: unknown, status = 200) {
  await route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  })
}

async function mockAgentApi(page: Page) {
  let currentDetail = successDetail
  await page.route('**/api/health', (route) =>
    fulfillJson(route, { status: 'ok' }),
  )
  await page.route(/\/api\/papers$/, (route) => fulfillJson(route, []))
  await page.route(
    /\/api\/agent\/conversations$/,
    async (route) => {
      if (route.request().method() === 'GET') {
        await fulfillJson(route, [])
        return
      }
      await fulfillJson(route, { conversation, runs: [] })
    },
  )
  await page.route(/\/api\/agent\/runs$/, async (route) => {
    currentDetail = successDetail
    await fulfillJson(route, currentDetail)
  })
  await page.route(/\/api\/agent\/runs\/run-1$/, (route) =>
    fulfillJson(route, currentDetail),
  )
  await page.route(
    /\/api\/agent\/runs\/run-1\/events\?after_seq=.*/,
    (route) =>
      route.fulfill({
        status: 204,
        contentType: 'text/event-stream',
        body: '',
      }),
  )
  await page.route(
    /\/api\/agent\/runs\/run-1\/approvals\/approval-1$/,
    async (route) => {
      currentDetail = successDetail
      await fulfillJson(route, currentDetail)
    },
  )
}

test('navigates to agent workspace and renders an evidence-backed run', async ({
  page,
}) => {
  await mockAgentApi(page)
  await page.goto('/')

  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: 'Agent' })
    .click()
  await expect(
    page.getByRole('heading', { name: 'Agent 工作台' }),
  ).toBeVisible()

  await page.getByLabel('Agent 任务').fill('设计检索对照实验')
  await page.getByRole('button', { name: '开始任务' }).click()

  await expect(page.getByRole('heading', { name: '执行计划' })).toBeVisible()
  await expect(page.getByText('qdrant_hybrid_search').first()).toBeVisible()
  await expect(page.getByRole('heading', { name: '证据与引用' })).toBeVisible()
  await expect(page.getByText('基于证据的实验建议。')).toBeVisible()
})

test('approval dialog resumes an awaiting run', async ({ page }) => {
  await mockAgentApi(page)
  await page.route(/\/api\/agent\/conversations$/, (route) =>
    fulfillJson(route, [
      {
        conversation,
        runs: [
          {
            ...run,
            status: 'WAITING_APPROVAL',
            finished_at: null,
          },
        ],
      },
    ]),
  )
  await page.route(/\/api\/agent\/runs\/run-1$/, (route) =>
    fulfillJson(route, waitingDetail),
  )
  await page.goto('/')
  await page
    .getByRole('navigation', { name: '工作区导航' })
    .getByRole('button', { name: 'Agent' })
    .click()
  await page.getByRole('button', { name: /plan_execute/ }).click()

  await expect(page.getByRole('heading', { name: '需要确认' })).toBeVisible()
  await page.getByRole('button', { name: '批准' }).click()
  await expect(page.getByRole('heading', { name: '需要确认' })).toHaveCount(0)
})
