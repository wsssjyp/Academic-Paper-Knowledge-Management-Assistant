import type { GraphResponse } from "./types";

export const relationNames: Record<string, string> = { BELONGS_TO: "所属方向", PROPOSES: "提出", COMPARES_WITH: "对比", IMPROVES_ON: "改进自" };
const text = (value: unknown) => typeof value === "string" ? value : "";
export const graphNodeLabel = (node: Record<string, unknown>) => text(node.label) || text(node.name) || text(node.title) || text(node.paper_id) || text(node.id) || "未命名节点";
export function graphLabels(graph: GraphResponse | null) {
  const labels = new Map<string, string>();
  for (const node of graph?.nodes ?? []) {
    for (const key of [node.id, node.paper_id, node.name]) if (typeof key === "string") labels.set(key, graphNodeLabel(node));
  }
  if (graph?.paper) labels.set(graph.paper.paper_id, graph.paper.title);
  return labels;
}
