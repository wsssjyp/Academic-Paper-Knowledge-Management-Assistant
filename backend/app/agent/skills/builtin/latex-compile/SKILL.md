---
name: latex-compile
description: Compile a pinned LaTeX version offline and preserve diagnostics.
---

Copy the pinned formal or candidate version into the authorized candidate directory.
Use latexmk with XeLaTeX, noninteractive mode, halt-on-error and no-shell-escape.
Keep the log linked to the input version. Fix only candidate files; perform at most
two repairs within the Run budget. Report missing facts with PDF and project ZIP.
Compilation success does not certify the university's thesis format requirements.
