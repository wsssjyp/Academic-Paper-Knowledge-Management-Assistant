import type { AgentRunDetail } from '@/types'

export function EvidencePanel({
  detail,
}: {
  detail: AgentRunDetail
}) {
  return (
    <section className="border-b border-neutral-200 bg-white p-4 sm:p-5">
      <h2 className="text-base font-semibold text-neutral-900">证据与引用</h2>
      {detail.answer ? (
        <article className="mt-3 whitespace-pre-wrap text-sm leading-6 text-neutral-800">
          {detail.answer.answer}
        </article>
      ) : (
        <p className="mt-3 text-sm text-neutral-500">尚未生成最终回答</p>
      )}

      {detail.answer?.claims.length ? (
        <div className="mt-4 space-y-2">
          {detail.answer.claims.map((claim) => (
            <div
              key={claim.claim_id}
              className="rounded-md border border-neutral-200 p-3 text-sm"
            >
              <p className="font-medium text-neutral-900">{claim.claim}</p>
              <p className="mt-1 text-xs text-neutral-500">
                {claim.evidence_ids.join(', ') || '无引用'}
              </p>
            </div>
          ))}
        </div>
      ) : null}

      {detail.evidence.length ? (
        <ul className="mt-4 space-y-2">
          {detail.evidence.map((evidence) => (
            <li
              key={evidence.id}
              className="rounded-md border border-neutral-200 p-3"
            >
              <div className="flex flex-wrap items-center gap-2 text-xs text-neutral-500">
                <span>{evidence.source_type}</span>
                {evidence.paper_id ? <span>{evidence.paper_id}</span> : null}
                {evidence.page ? <span>page {evidence.page}</span> : null}
              </div>
              <p className="mt-2 line-clamp-4 text-sm text-neutral-700">
                {evidence.excerpt}
              </p>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  )
}
