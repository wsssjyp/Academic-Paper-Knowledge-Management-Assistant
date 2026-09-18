import { CheckCircle2, CircleDashed, Clock3, XCircle } from 'lucide-react'
import { StatusPill } from '@/components/StatusPill'
import type { AgentRunDetail, AgentStep, AgentToolCall } from '@/types'

function stepIcon(step: AgentStep) {
  if (step.status === 'SUCCEEDED') return CheckCircle2
  if (step.status === 'FAILED') return XCircle
  if (step.status === 'RUNNING') return Clock3
  return CircleDashed
}

function toolIcon(call: AgentToolCall) {
  if (call.status === 'SUCCEEDED') return CheckCircle2
  if (call.status === 'FAILED' || call.status === 'UNKNOWN') return XCircle
  if (call.status === 'EXECUTING') return Clock3
  return CircleDashed
}

export function AgentRunTimeline({
  detail,
}: {
  detail: AgentRunDetail
}) {
  const callsByStep = new Map(
    detail.tool_calls.map((call) => [call.step_id, call]),
  )

  return (
    <section className="border-b border-neutral-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-neutral-900">执行计划</h2>
          <p className="mt-1 text-sm text-neutral-500">
            {detail.plan?.summary || '等待 Router 生成计划'}
          </p>
        </div>
        <StatusPill
          connected={
            detail.run.status === 'RUNNING' ||
            detail.run.status === 'SUCCEEDED'
          }
        />
      </div>

      {detail.steps.length ? (
        <ol className="mt-4 space-y-3">
          {detail.steps.map((step, index) => {
            const StepIcon = stepIcon(step)
            const call = callsByStep.get(step.id)
            const CallIcon = call ? toolIcon(call) : CircleDashed
            return (
              <li
                key={step.id}
                className="rounded-md border border-neutral-200 bg-neutral-50 p-3"
              >
                <div className="flex items-start gap-3">
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white text-xs font-semibold text-neutral-600">
                    {index + 1}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <StepIcon className="h-4 w-4 text-neutral-500" aria-hidden="true" />
                      <span className="font-medium text-neutral-900">
                        {step.tool_name}
                      </span>
                      <span className="text-xs text-neutral-500">
                        {step.status}
                      </span>
                    </div>
                    <p className="mt-1 break-words font-mono text-xs text-neutral-500">
                      {JSON.stringify(step.args_json)}
                    </p>
                    {call ? (
                      <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-neutral-200 pt-2 text-xs text-neutral-500">
                        <CallIcon className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>{call.tool_name}</span>
                        <span>attempt {call.attempt}</span>
                        <span>{call.status}</span>
                      </div>
                    ) : null}
                  </div>
                </div>
              </li>
            )
          })}
        </ol>
      ) : (
        <p className="mt-4 text-sm text-neutral-500">暂无可执行步骤</p>
      )}
    </section>
  )
}
