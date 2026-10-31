"use client";

import { useState } from "react";
import Markdown from "./Markdown";
import type { RunInterrupt } from "@/lib/types";

export default function InformationRequestForm({ interrupt, busy, onSubmit }: {
  interrupt: RunInterrupt; busy: boolean; onSubmit: (information: string) => Promise<void>;
}) {
  const questions = interrupt.questions?.length ? interrupt.questions : [{ question: interrupt.clarification || interrupt.question || "请补充任务所需信息" }];
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const ready = questions.every((_, index) => answers[index]?.trim());
  return <form aria-label="补充信息" onSubmit={(event) => {
    event.preventDefault();
    if (ready && !busy) void onSubmit(questions.map((item, index) => `问题：${item.question}\n回答：${answers[index].trim()}`).join("\n\n"));
  }} className="mx-auto mb-4 max-w-3xl rounded-xl border border-sky-200 bg-sky-50 p-4">
    <h2 className="text-sm font-semibold text-sky-950">需要补充信息</h2>
    {interrupt.reason && <p className="mt-1 text-xs text-slate-500">{interrupt.reason}</p>}
    <div className="mt-3 space-y-3">{questions.map((item, index) => <fieldset key={index} className="rounded-lg border border-sky-100 bg-white p-3">
      <legend className="sr-only">问题 {index + 1}</legend>
      <div id={`question-${index}`} className="text-sm font-medium text-slate-800"><span className="mr-2 text-sky-700">{index + 1}.</span><Markdown>{item.question}</Markdown></div>
      {item.suggestion && <div className="mt-2 rounded-md bg-slate-50 p-2 text-sm text-slate-600"><span className="font-medium">建议：</span><Markdown>{item.suggestion}</Markdown><button type="button" disabled={busy} className="mt-1 text-xs text-sky-800 underline" onClick={() => setAnswers((current) => ({ ...current, [index]: item.suggestion! }))}>采用建议</button></div>}
      <textarea aria-labelledby={`question-${index}`} placeholder={questions.length === 1 ? "补充信息" : "填写你的回答，也可以采用上方建议"} value={answers[index] ?? ""} onChange={(event) => setAnswers((current) => ({ ...current, [index]: event.target.value }))} disabled={busy} className="mt-2 min-h-20 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-sky-600" />
    </fieldset>)}</div>
    <button type="submit" disabled={busy || !ready} className="mt-3 rounded-lg bg-sky-800 px-4 py-2 text-xs font-medium text-white disabled:opacity-50">{busy ? "正在提交…" : "提交补充"}</button>
  </form>;
}
