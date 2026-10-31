# Phase 26 memory panel design and verification

- Question: which project facts are currently usable, and which proposed corrections need a decision?
- Objects: memory value, kind, project/global scope, status, fixed flag, revision, validity, source timestamp, evidence hash, replacement relation and sync backlog.
- Primary work: examine a pending correction beside its old value and original user wording, then confirm or reject it.
- Identity: the existing paper assistant workspace typography/palette is retained. Source excerpts, immutable versions and chapter progress make the panel specific to the research workflow.
- Style: achromatic-ledger, seed 876803474, no redraw. The panel stays within the existing 420px auxiliary rail; one column plus 16px padding on each side closes the width. Status colour only signals pending/degraded/error states; no chart is needed.
- Actual Edge screenshots: `1440.png`, `768.png`, `390.png`. All were visually inspected. The panel has no horizontal overflow at these widths. The refresh, source, edit and state actions remain visible and wrap within the panel.
- `memory-preview.html` is an exported snapshot of the actual rendered memory subtree, with the existing Geist font embedded for reproducible offline visual inspection. Its fixture values are test data and are not used by production code.
- Scoped skill inspector: `inspect-memory/report.json`, zero failures, one `hero-void` warning at desktop width. The empty surround is intentional because this snapshot preserves the auxiliary panel's 420px width instead of stretching the working rail into a full-page dashboard.
- Whole-workbench inspector: `inspect/report.json` additionally flags the existing star marker in the file tree, floating auxiliary overlay shadow, code-editor edge text/contrast, empty PDF preview and relative font URL in the exported full-page snapshot. Those are outside this panel's change scope; actual browser screenshots retain the loaded app font. No claim that the entire pre-existing workbench passes the skill inspector is made.
- Source lint: zero failures. `shadow` text is a mode literal, not a CSS shadow. Monospace is limited to fact keys, SHA-256 evidence and the existing editable Markdown note.

All browser fixtures use mocked API responses. Real PostgreSQL/Qdrant/model integration and application rollout remain separate acceptance work.
