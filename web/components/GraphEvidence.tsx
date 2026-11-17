import Link from "next/link";

const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const rows = (value: unknown) => Array.isArray(value) ? value.map(record) : [];
const text = (value: unknown) => typeof value === "string" ? value : "";
const strings = (value: unknown) => Array.isArray(value) ? value.map(text).filter(Boolean) : [];

const conditionLabels: Record<string, string> = {
  task: "任务", dataset: "数据集", dataset_version: "数据集版本", split: "数据划分",
  metric: "指标", unit: "单位", protocol: "实验协议",
};
const coverageLabels: Record<string, string> = {
  graph_unavailable: "图索引暂不可用。",
  expansion_unavailable: "跨论文扩展暂不可用，已保留来源论文断言。",
  no_indexed_evidence: "图索引中暂无可引用的改进断言。",
  no_current_evidence: "图索引中的断言暂无可核对的当前原文。",
  no_current_experiments: "这篇论文暂无可引用的实验记录。",
  no_verified_peers: "暂无可引用的同数据集实验。",
};
const comparisonLabels: Record<string, string> = {
  matching_reported_conditions: "已报告条件一致",
  different_conditions: "实验条件不同",
  unknown_conditions: "实验条件未报告完整",
};
const tagLabels: Record<string, string> = { dataset: "数据集", method: "方法", direction: "方向" };

export default function GraphEvidence({ output }: { output: unknown }) {
  const result = record(output);
  const graph = record(result.graph);
  const lineage = record(graph.method_lineage);
  const experiments = record(graph.experiment_comparison);
  const retrieval = record(result.graph_retrieval);
  const claims = rows(lineage.claims);
  const claimsById = new Map(claims.map((claim) => [text(claim.id), claim]));
  const paths = rows(lineage.paths).flatMap((path) => {
    const steps = strings(path.claim_ids).map((id) => claimsById.get(id));
    const methods = strings(path.methods);
    return methods.length === 3 && steps.length === 2 && steps[0] && steps[1]
      ? [{ methods, steps: [steps[0], steps[1]] }] : [];
  });
  const comparisons = rows(experiments.comparisons);
  const sourceExperiments = comparisons.length ? [] : rows(experiments.experiments);
  const tags = rows(retrieval.shared_tags).filter((tag) => text(tag.shared_tag));
  const sources = new Map(rows(result.evidence)
    .filter((item) => text(item.chunk_id))
    .map((item) => [text(item.chunk_id), item]));
  const notices = [...new Set([lineage, experiments, retrieval]
    .map((item) => coverageLabels[text(item.status)]).filter(Boolean))];

  if (!claims.length && !comparisons.length && !sourceExperiments.length && !tags.length && !notices.length) return null;

  function citation(row: Record<string, unknown>) {
    const source = sources.get(text(row.chunk_id));
    const paperId = text(source?.paper_id) || text(row.paper_id);
    if (!paperId) return null;
    const metadata = record(source?.metadata);
    const start = metadata.page_start;
    const end = metadata.page_end;
    const location = typeof start === "number"
      ? `第 ${start}${typeof end === "number" && end !== start ? `–${end}` : ""} 页`
      : text(metadata.section);
    return <span className="text-xs text-slate-600 [overflow-wrap:anywhere]">
      <Link className="text-teal-800 underline underline-offset-2" href={`/library/${encodeURIComponent(paperId)}`}>
        {text(source?.title) || "查看来源论文"}
      </Link>{location && <> · {location}</>}
    </span>;
  }

  function supportingQuote(row: Record<string, unknown>, field: "quote" | "evidence_quote") {
    const quote = text(row[field]);
    return <div className="min-w-0 [overflow-wrap:anywhere]">
      {quote && <blockquote className="mb-1 border-l-2 border-slate-200 pl-2 text-sm leading-relaxed text-slate-700">{quote}</blockquote>}
      {citation(row)}
    </div>;
  }

  function experiment(row: Record<string, unknown>) {
    return <div className="min-w-0 space-y-1">
      <p className="font-medium text-slate-800 [overflow-wrap:anywhere]">
        {[text(row.method), text(row.metric), text(row.value), text(row.unit)].filter(Boolean).join(" · ")}
      </p>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 text-xs leading-relaxed">
        {Object.entries(conditionLabels).filter(([key]) => key !== "metric" && key !== "unit").map(([key, label]) =>
          <div className="contents" key={key}><dt className="text-slate-500">{label}</dt><dd className="[overflow-wrap:anywhere]">{text(row[key]) || "未注明"}</dd></div>
        )}
      </dl>
      {supportingQuote(row, "evidence_quote")}
    </div>;
  }

  const shown = new Set(paths.flatMap(({ steps }) => steps.map((claim) => text(claim.id))));
  return <details className="mt-2 border-t border-slate-200 pt-2">
    <summary className="w-fit cursor-pointer rounded py-1 font-medium text-slate-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2">关系证据</summary>
    <div className="mt-2 min-w-0 space-y-4">
      {!!notices.length && <ul className="space-y-1 text-xs text-slate-600">{notices.map((notice) => <li key={notice}>{notice}</li>)}</ul>}
      {!!claims.length && <section aria-label="方法演进" className="space-y-2">
        <h4 className="font-medium text-slate-800">方法演进</h4>
        {paths.map(({ methods, steps }, index) => <div className="space-y-2" key={index}>
          <p className="font-medium text-slate-800 [overflow-wrap:anywhere]">{methods.join(" → ")}</p>
          {steps.map((step) => <div key={text(step.id)}>{supportingQuote(step, "quote")}</div>)}
        </div>)}
        {claims.filter((claim) => !shown.has(text(claim.id))).map((claim, index) => <div className="space-y-1" key={index}>
          <p className="text-slate-800 [overflow-wrap:anywhere]">{text(claim.subject)} → {text(claim.baseline)}</p>
          {supportingQuote(claim, "quote")}
        </div>)}
      </section>}
      {(comparisons.length > 0 || sourceExperiments.length > 0) && <section aria-label="实验条件" className="space-y-2">
        <h4 className="font-medium text-slate-800">实验条件</h4>
        {comparisons.map((pair, index) => {
          const missing = strings(pair.missing).map((key) => conditionLabels[key]).filter(Boolean);
          const different = strings(pair.different).map((key) => conditionLabels[key]).filter(Boolean);
          return <div key={index} className="space-y-2 border-t border-slate-200 pt-2">
            <p className="text-xs font-medium text-slate-800">{comparisonLabels[text(pair.status)] || "可比性待确认"}</p>
            {!!different.length && <p className="text-xs">不同条件：{different.join("、")}</p>}
            {!!missing.length && <p className="text-xs">缺失条件：{missing.join("、")}</p>}
            <div className="grid min-w-0 gap-3 sm:grid-cols-2">{experiment(record(pair.left))}{experiment(record(pair.right))}</div>
          </div>;
        })}
        {sourceExperiments.map((row, index) => <div key={index}>{experiment(row)}</div>)}
      </section>}
      {!!tags.length && <section aria-label="共享标签">
        <h4 className="mb-1 font-medium text-slate-800">共享标签</h4>
        <ul className="space-y-1">{tags.map((tag, index) => <li key={index} className="flex flex-wrap items-baseline gap-x-2 [overflow-wrap:anywhere]">
          <span>{tagLabels[text(tag.shared_tag_type)] || "标签"} · {text(tag.shared_tag)}</span>{citation(tag)}
        </li>)}</ul>
      </section>}
    </div>
  </details>;
}
