# Unified evaluation — 2026-10-31

The delivered report is `docs/testing/unified-evaluation-2026-10-31.md`.
Its sibling directory contains JSON, JUnit, model predictions, browser screenshots,
PDF, ZIP, SSE and per-suite reports. Existing application data/config is untouched.

`launch.py` derives a dedicated Compose stack from the recent-smoke scaffold,
loads provider credentials into subprocess environment only, and uses new volumes.
It enables context, Router and user sandbox execution on the dedicated API.
`SMOKE_AGENT_MAX_TOKENS` defaults to the code baseline of 20000; the second cohort
explicitly used the current local configured value 500000. Other settings and
tested source hashes are in the evidence. The two cohorts are not a controlled A/B.

These probes call real providers and create synthetic data. Re-running writes to
the dated evidence paths: preserve the original report and choose fresh output
locations before another evaluation. The intent capture refuses existing output.
Do not point the probes at application volumes/databases. Do not claim production
latency, gold-label accuracy or financial cost from this small evaluation.

The report lists the command sequence. `retrieval_probe.py` and `context_seed.py`
run inside the dedicated API container. `collect_evidence.py` reads allowlisted
settings and checkpoints before shutdown. `summarize.py` computes disjoint cohorts
and writes the report; `finalize_evidence.py` verifies dedicated-container cleanup,
checks report files for configured provider keys, and records artifact SHA-256.

The independent frontend source copy remains ignored under the dated evidence
directory because automatic review rejected its cleanup. Its node_modules is a
junction to the real frontend dependencies; do not recursively follow it.

No tests in this harness mark a project phase complete. Failed, waiting, skipped,
blocked and not-run outcomes retain distinct meanings.
