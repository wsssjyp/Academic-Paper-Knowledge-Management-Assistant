"use client";

import { useState } from "react";

export default function PdfPreview({ src }: { src: string }) {
  const [failed, setFailed] = useState(false);
  return <>
    <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-white px-3 py-2 text-xs text-slate-500">
      <p>{failed ? "内嵌预览加载失败，请在新窗口打开或下载 PDF。" : "内嵌预览若为空白，可在新窗口打开 PDF。"}</p>
      <a className="shrink-0 font-medium text-teal-800 underline" href={src} target="_blank" rel="noopener noreferrer">新窗口打开 PDF</a>
    </div>
    <iframe title="论文 PDF 预览" src={src} className="min-h-64 w-full flex-1 border-0" onError={() => setFailed(true)} />
  </>;
}
