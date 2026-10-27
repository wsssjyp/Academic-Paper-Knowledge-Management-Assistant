"use client";

import Link from "next/link";
import Markdown from "./Markdown";
import { api } from "@/lib/api";
import type { FinalAnswer, Message } from "@/lib/types";

export function messageText(message: Message): string {
  if (message.answer) return message.answer.summary;
  if (typeof message.content !== "string") return message.content.map((block) => typeof block.text === "string" ? block.text : "").join("\n");
  if (["assistant", "ai"].includes(message.role)) {
    try { const parsed = JSON.parse(message.content); if (typeof parsed.summary === "string") return parsed.summary; } catch { if (message.content.trim().startsWith("{")) return "该历史回答的结构不完整，请继续追问以获取完整说明。"; }
  }
  return message.content;
}

/** Export the whole persisted answer, including the sections rendered as cards. */
export function messageMarkdown(message: Message): string {
  let answer = message.answer;
  if (!answer && typeof message.content === "string" && ["assistant", "ai"].includes(message.role)) {
    try { const parsed = JSON.parse(message.content); if (typeof parsed.summary === "string") answer = parsed; } catch { /* Plain text. */ }
  }
  if (!answer) return messageText(message);
  const parts = [answer.summary];
  for (const [index, experiment] of (answer.experiments ?? []).entries()) {
    parts.push(`## 方案 ${index + 1} · ${experiment.title}`, experiment.objective,
      `### 依据\n${experiment.rationale}`, `方法：${experiment.methods.join("、")}\n\n数据集：${experiment.datasets.join("、")}`,
      `### 评估方式\n${experiment.evaluation}`, `关联证据：${experiment.evidence_ids.join("、") || "待补充"}`);
  }
  if (answer.claims?.length) parts.push("## 研究结论", ...answer.claims.map((claim) => JSON.stringify(claim)));
  if (answer.citations?.length) parts.push("## 参考来源", ...answer.citations.map((citation, index) => {
    const title = String(citation.title ?? citation.source_id ?? citation.paper_id ?? "项目材料");
    const link = typeof citation.paper_id === "string" ? `[${title}](${new URL(`/library/${encodeURIComponent(citation.paper_id)}`, window.location.origin)})` : title;
    return `[${String(citation.evidence_id ?? index + 1)}] ${link}${citation.location ? ` · ${typeof citation.location === "string" ? citation.location : JSON.stringify(citation.location)}` : ""}`;
  }));
  for (const [heading, lines] of [["风险与限制", answer.risks], ["待补充", answer.missing_facts], ["下一步", answer.next_steps]] as const) {
    if (lines?.length) parts.push(`## ${heading}`, lines.map((line) => `- ${line}`).join("\n"));
  }
  for (const artifact of answer.artifacts ?? []) {
    const id = artifact.artifact_id ?? artifact.id;
    if (typeof id === "string") parts.push(`[下载 ${String(artifact.name ?? id)}](${new URL(api.artifactDownloadUrl(id), window.location.origin)})`);
  }
  if (answer.candidate_versions?.length) parts.push("候选修改：\n" + answer.candidate_versions.map((candidate) => JSON.stringify(candidate)).join("\n"));
  return parts.join("\n\n");
}

export function AnswerCards({ answer, projectId }: { answer: FinalAnswer; projectId?: string | null }) {
  return <div className="mt-4 space-y-3">
    {answer.experiments?.map((experiment, index) => <article key={experiment.id} className="rounded-xl border border-teal-200 bg-white p-4">
      <h3 className="font-semibold text-teal-900">方案 {index + 1} · {experiment.title}</h3>
      <div className="mt-2"><Markdown>{experiment.objective}</Markdown></div>
      <dl className="mt-3 space-y-2 text-sm"><div><dt className="font-medium">依据</dt><dd className="text-slate-600"><Markdown>{experiment.rationale}</Markdown></dd></div><div><dt className="font-medium">方法与数据集</dt><dd>{experiment.methods.join("、")} · {experiment.datasets.join("、")}</dd></div><div><dt className="font-medium">评估方式</dt><dd><Markdown>{experiment.evaluation}</Markdown></dd></div></dl>
      <p className="mt-3 text-xs text-slate-500">拟议实验 · 关联证据：{experiment.evidence_ids.join("、") || "待补充"}</p>
    </article>)}
    {!!answer.citations?.length && <div className="rounded-lg border border-slate-200 p-3"><h3 className="text-xs font-semibold text-slate-600">参考来源</h3>{answer.citations.map((citation, index) => {
      const paperId = typeof citation.paper_id === "string" ? citation.paper_id : null;
      return <p key={String(citation.evidence_id ?? index)} className="mt-2 text-sm">[{String(citation.evidence_id ?? index + 1)}] {paperId ? <Link href={`/library/${encodeURIComponent(paperId)}`} className="text-teal-800 underline">{String(citation.title ?? citation.source_id ?? paperId)}</Link> : String(citation.title ?? citation.source_id ?? citation.evidence_id ?? "项目材料")}{citation.location ? ` · ${typeof citation.location === "string" ? citation.location : JSON.stringify(citation.location)}` : ""}</p>;
    })}</div>}
    {!!answer.risks?.length && <div><h3 className="font-medium">风险与限制</h3><Markdown>{answer.risks.map((text) => `- ${text.replace(/\n/g, "\n  ")}`).join("\n")}</Markdown></div>}
    {!!answer.missing_facts?.length && <div className="text-amber-800">待补充：<Markdown>{answer.missing_facts.join("；")}</Markdown></div>}
    {!!answer.next_steps?.length && <div><h3 className="font-medium">下一步</h3><Markdown>{answer.next_steps.map((text, i) => `${i + 1}. ${text.replace(/\n/g, "\n   ")}`).join("\n")}</Markdown></div>}
    {answer.artifacts?.map((artifact, index) => { const id = artifact.artifact_id ?? artifact.id; return typeof id === "string" ? <a key={id} className="mr-3 inline-block text-teal-800 underline" href={api.artifactDownloadUrl(id)}>下载 {String(artifact.name ?? `产物 ${index + 1}`)}</a> : null; })}
    {!!answer.candidate_versions?.length && <Link className="block text-teal-800 underline" href={projectId ? `/draft?project_id=${encodeURIComponent(projectId)}` : "/draft"}>在论文草稿中查看并接受候选修改</Link>}
  </div>;
}
