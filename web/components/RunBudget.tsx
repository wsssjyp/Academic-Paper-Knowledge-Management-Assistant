"use client";

import { useState } from "react";
import type { BudgetRetry, Run, TaskBudget } from "@/lib/types";

const fields = [
  ["max_tokens", "累计Token上限", 1], ["max_cost", "累计费用上限（美元）", 0.01],
  ["max_time_ms", "活跃执行上限（分钟）", 1], ["max_iterations", "模型请求上限", 1],
  ["max_tool_calls", "工具调用上限", 1],
] as const;

export function BudgetFields({ value, onChange, disabled = false }: { value: TaskBudget; onChange: (value: TaskBudget) => void; disabled?: boolean }) {
  return <fieldset disabled={disabled} className="space-y-3 border-t pt-3">
    <legend className="text-xs font-medium">任务总额度（可选）</legend>
    <p className="text-xs leading-5 text-slate-500">留空沿用服务端配置。未设置总Token或费用上限时，仍受时间和调用次数限制。</p>
    {fields.map(([key, label, step]) => <label key={key} className="block text-xs">{label}
      <input type="number" min={step} step={step} aria-label={label} value={value[key] == null ? "" : key === "max_time_ms" ? value[key]! / 60000 : value[key]!}
        onChange={(event) => {
          const next = { ...value };
          if (!event.target.value) delete next[key];
          else next[key] = Number(event.target.value) * (key === "max_time_ms" ? 60000 : 1);
          onChange(next);
        }} className="mt-1 w-full rounded border p-2 tabular-nums" />
    </label>)}
  </fieldset>;
}

export function RunBudgetStatus({ run, busy, checkpointId, onRetry }: { run: Run; busy: boolean; checkpointId?: string | null; onRetry: (payload: BudgetRetry) => Promise<void> }) {
  const [raised, setRaised] = useState("");
  const snapshot = run.state?.budget_state;
  const model = run.input?.execution_policy?.models?.answer;
  const stop = run.state?.error_detail?.budget;
  const key = stop ? `max_${stop.dimension}` as keyof TaskBudget : undefined;
  const field = fields.find(([name]) => name === key);
  const checkpoint = run.checkpoint_id || run.state?.checkpoint_id || checkpointId;
  const scale = key === "max_time_ms" ? 60000 : 1;
  const value = Number(raised) * scale;
  const valid = !!field && raised !== "" && Number.isFinite(value) && value > Math.max(stop?.limit ?? 0, stop?.used ?? 0) && (key === "max_cost" || Number.isInteger(value));
  if (!snapshot && !model && !stop) return null;
  return <section aria-label="任务预算" className="mx-4 mb-2 border-t border-slate-200 pt-2 text-xs text-slate-600">
    {model && <p className="break-words">模型窗口 {model.context_window?.toLocaleString() ?? "未知"} Token · 可用输入 {model.input_budget?.toLocaleString() ?? "未知"} · 规格来源：{model.source || "未提供"}</p>}
    {snapshot && <p className="mt-1 tabular-nums">已知用量 {snapshot.tokens?.toLocaleString() ?? "未知"} Token · 模型请求 {snapshot.iterations ?? "未知"} 次 · 工具调用 {snapshot.tool_calls ?? "未知"} 次 · 费用 {snapshot.cost == null ? "未知" : `$${snapshot.cost.toFixed(4)}`}</p>}
    {stop && <div className="mt-2 space-y-2">
      <p>已达到{field?.[1] ?? stop.dimension}。已完成成果与累计用量保留；继续前需明确提高上限，结果未知的操作仍须先核对。</p>
      {field && run.status === "failed" && run.state?.error_detail?.next_action !== "reconcile" && <div className="flex flex-wrap items-end gap-2">
        <label className="min-w-0">新的{field[1]}
          <input aria-label={`新的${field[1]}`} type="number" min={(Math.max(stop.limit, stop.used) + field[2] * scale) / scale} step={field[2]} value={raised} onChange={(event) => setRaised(event.target.value)} className="mt-1 block w-44 max-w-full rounded border p-2 tabular-nums" />
        </label>
        <button type="button" disabled={busy || !valid || !checkpoint} onClick={() => { if (valid && checkpoint && key) void onRetry({ checkpoint_id: checkpoint, budget: { [key]: value } }); }} className="rounded border px-3 py-2 disabled:opacity-50">提高上限并继续</button>
        {!checkpoint && <p>缺少恢复检查点，请刷新会话状态后再继续。</p>}
      </div>}
    </div>}
  </section>;
}
