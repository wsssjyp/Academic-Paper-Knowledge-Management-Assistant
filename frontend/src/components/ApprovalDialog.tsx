import { useState } from 'react'
import type { AgentApproval } from '@/types'

export function ApprovalDialog({
  approval,
  busy,
  onDecision,
}: {
  approval: AgentApproval | null
  busy: boolean
  onDecision: (approved: boolean, reason?: string) => void
}) {
  const [reason, setReason] = useState('')

  if (!approval) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/30 p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="approval-dialog-title"
        className="w-full max-w-md rounded-lg border border-neutral-200 bg-white p-5 shadow-xl"
      >
        <h2
          id="approval-dialog-title"
          className="text-base font-semibold text-neutral-900"
        >
          需要确认
        </h2>
        <p className="mt-2 text-sm text-neutral-600">
          该工具会产生图谱写入副作用，确认后才会执行。
        </p>
        <label className="mt-4 block text-sm font-medium text-neutral-700">
          备注
          <textarea
            className="mt-1 min-h-20 w-full rounded-md border border-neutral-300 px-3 py-2 text-sm outline-none focus:border-indigo-500"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
          />
        </label>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => onDecision(false, reason || undefined)}
            className="h-9 rounded-md border border-neutral-300 px-3 text-sm font-medium text-neutral-700 hover:bg-neutral-50 disabled:opacity-50"
          >
            拒绝
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => onDecision(true, reason || undefined)}
            className="h-9 rounded-md bg-indigo-600 px-3 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            批准
          </button>
        </div>
      </div>
    </div>
  )
}
