"use client";

import { useEffect, useRef } from "react";
import { basicSetup } from "codemirror";
import { EditorView, Decoration, type DecorationSet, GutterMarker, gutter } from "@codemirror/view";
import { EditorState, StateEffect, StateField, RangeSet, ChangeSet } from "@codemirror/state";
import { StreamLanguage } from "@codemirror/language";
import { presentableDiff } from "@codemirror/merge";
import { stex } from "@codemirror/legacy-modes/mode/stex";

class DeletedLines extends GutterMarker {
  constructor(readonly text: string) { super(); }
  toDOM() { const details = document.createElement("details"); details.className = "cm-deletion"; const summary = document.createElement("summary"); summary.textContent = "−"; summary.title = "查看删除内容"; const pre = document.createElement("pre"); pre.textContent = this.text; details.append(summary, pre); return details; }
}
const resetChanges = StateEffect.define<{ base: string; agent: string }>();
const changes = StateField.define<{ marks: DecorationSet; removed: RangeSet<DeletedLines> }>({
  create: () => ({ marks: Decoration.none, removed: RangeSet.empty }),
  update(value, transaction) {
    let marks = value.marks.map(transaction.changes), removed = value.removed.map(transaction.changes);
    if (transaction.docChanged && !transaction.effects.some((effect) => effect.is(resetChanges))) {
      const ranges: ReturnType<ReturnType<typeof Decoration.mark>["range"]>[] = [];
      transaction.changes.iterChangedRanges((_a, _b, from, to) => {
        const start = transaction.state.doc.lineAt(from).from, end = transaction.state.doc.lineAt(to).to;
        marks = marks.update({ filter: (a, b) => b <= start || a >= end });
        if (end > start) ranges.push(Decoration.mark({ class: "cm-human-change" }).range(start, end));
      });
      marks = marks.update({ add: ranges, sort: true });
    }
    for (const effect of transaction.effects) if (effect.is(resetChanges)) {
      const { base, agent } = effect.value;
      const current = transaction.state.doc.toString();
      const humanChanges = presentableDiff(agent, current, { timeout: 40 });
      const mapping = ChangeSet.of(humanChanges.map((change) => ({ from: change.fromA, to: change.toA, insert: current.slice(change.fromB, change.toB) })), agent.length);
      const additions: ReturnType<ReturnType<typeof Decoration.mark>["range"]>[] = [];
      const deletions: ReturnType<DeletedLines["range"]>[] = [];
      for (const change of presentableDiff(base, agent, { timeout: 40 })) {
        const from = mapping.mapPos(change.fromB, 1), to = mapping.mapPos(change.toB, -1);
        if (from < to) additions.push(Decoration.mark({ class: "cm-agent-change" }).range(from, to));
        if (change.fromA < change.toA) deletions.push(new DeletedLines(base.slice(change.fromA, change.toA)).range(transaction.state.doc.lineAt(Math.min(from, transaction.state.doc.length)).from));
      }
      marks = Decoration.set(additions, true);
      for (const change of humanChanges) {
        marks = marks.update({ filter: (from, to) => to <= change.fromB || from >= change.toB });
        if (change.fromB < change.toB) marks = marks.update({ add: [Decoration.mark({ class: "cm-human-change" }).range(change.fromB, change.toB)], sort: true });
        if (change.fromA < change.toA) deletions.push(new DeletedLines(agent.slice(change.fromA, change.toA)).range(transaction.state.doc.lineAt(change.fromB).from));
      }
      removed = RangeSet.of(deletions, true);
    }
    return { marks, removed };
  },
  provide: (field) => EditorView.decorations.from(field, (value) => value.marks),
});

export default function LatexEditor({ fileId = "main", value, base, agent, onChange, jump, onSelectionChange }: { fileId?: string; value: string; base: string; agent: string; onChange: (value: string) => void; jump?: { line: number; token: number } | null; onSelectionChange?: (selection: { start: number; end: number } | null) => void }) {
  const element = useRef<HTMLDivElement>(null), editor = useRef<EditorView | null>(null), notify = useRef(onChange);
  const selectionNotify = useRef(onSelectionChange);
  selectionNotify.current = onSelectionChange;
  const documents = useRef(new Map<string, { state: EditorState; scroll: number }>());
  const currentFile = useRef(fileId);
  const createState = useRef<(text: string) => EditorState>(() => EditorState.create());
  notify.current = onChange;
  useEffect(() => {
    if (!element.current) return;
    createState.current = (text) => EditorState.create({ doc: text, extensions: [basicSetup, StreamLanguage.define(stex), changes, gutter({ class: "cm-deleted-gutter", markers: (view) => view.state.field(changes).removed }), EditorView.updateListener.of((update) => { if (update.selectionSet || update.docChanged) { const range = update.state.selection.main; selectionNotify.current?.(range.empty ? null : { start: update.state.doc.lineAt(range.from).number, end: update.state.doc.lineAt(Math.max(range.from, range.to - 1)).number }); } if (update.docChanged && update.transactions.some((transaction) => transaction.isUserEvent("input") || transaction.isUserEvent("delete") || transaction.isUserEvent("undo") || transaction.isUserEvent("redo"))) notify.current(update.state.doc.toString()); }), EditorView.contentAttributes.of({ "aria-label": "LaTeX 代码编辑器" }), EditorView.theme({ "&": { height: "100%", fontSize: "13px" }, ".cm-scroller": { overflow: "auto", fontFamily: "ui-monospace, monospace" }, ".cm-content": { minHeight: "300px" } })] });
    const view = new EditorView({ parent: element.current, state: createState.current(value) });
    view.dispatch({ effects: resetChanges.of({ base, agent }) });
    editor.current = view;
    return () => { view.destroy(); editor.current = null; };
    // Keep one state per file so switching preserves selection and undo history.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const view = editor.current;
    if (!view || currentFile.current === fileId) return;
    documents.current.set(currentFile.current, { state: view.state, scroll: view.scrollDOM.scrollTop });
    const previous = documents.current.get(fileId);
    view.setState(previous?.state ?? createState.current(value));
    view.scrollDOM.scrollTop = previous?.scroll ?? 0;
    currentFile.current = fileId;
    selectionNotify.current?.(null);
  }, [fileId]);
  useEffect(() => { const view = editor.current; if (view && view.state.doc.toString() !== value) view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } }); }, [value]);
  useEffect(() => { editor.current?.dispatch({ effects: resetChanges.of({ base, agent }) }); }, [base, agent]);
  useEffect(() => { const view = editor.current; if (!view || !jump) return; const line = view.state.doc.line(Math.max(1, Math.min(jump.line, view.state.doc.lines))); view.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: "center" }) }); view.focus(); }, [jump]);
  return <div ref={element} className="h-full min-h-0 overflow-hidden" />;
}
