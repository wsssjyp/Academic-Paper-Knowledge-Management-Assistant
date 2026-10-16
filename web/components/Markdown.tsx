"use client";

import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";

/** The same parser handles incomplete streams and persisted final answers. */
export default function Markdown({ children }: { children: string }) {
  return <div className="research-markdown"><ReactMarkdown
    skipHtml
    remarkPlugins={[remarkGfm, remarkMath]}
    rehypePlugins={[[rehypeKatex, { trust: false, strict: "ignore", throwOnError: false }]]}
    urlTransform={defaultUrlTransform}
    components={{
      a: ({ node: _node, ...props }) => <a {...props} rel="noopener noreferrer" />,
      table: ({ node: _node, ...props }) => <div className="markdown-table-scroll"><table {...props} /></div>,
    }}
  >{children}</ReactMarkdown></div>;
}
