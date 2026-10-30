# Intent Router evaluation fixtures

240 synthetic, individually authored Chinese/English cases: `dev.jsonl` has 160,
`holdout.jsonl` has 80. Each of the six existing task kinds has 40 cases overall.
The corpus is an agent-authored regression baseline, not a claim of independent
human annotation or user acceptance. Domain experts should review the labels
before these files are described as a human-validated gold set.

Each line has `id`, `split`, `text`, `context`, and `expected`. Context is fictional
and contains only the references needed to resolve the request. Data quoted in
the current user message uses `message:user-current`; selected sources use
`paper:p1`, `paper:p2`, and `material:m1`. Draft paths and source IDs are fixtures,
not production resources. An integration harness must register them in its own
isolated scope. A historical `previous_decision` is navigation data, not permission.

`expected` labels the ordered action list, minimum professional roles, task kind,
clarification requirement, essential slots, explicit prohibitions, and (where
material) the relation and task dependencies. Slots are partial labels keyed by
task index; unlabelled optional details do not fail the slot metric. Clinical
examples contain invented, non-personal numbers. No user conversation or private
paper text was copied into this corpus.

The dev set may inform prompts. Do not load holdout labels or holdout examples
into the Router prompt, few-shot retrieval, or prompt tuning. Freeze a model and
prompt version before evaluating holdout. Record a new evaluation version if
the holdout is inspected to tune behavior.

## Offline predictions

Optional provider capture (paid network calls require an explicit `--live`):

```powershell
python scripts/predict_intent_router.py --live --split dev --limit 5 --output predictions-smoke.jsonl
python scripts/predict_intent_router.py --live --split holdout --output predictions-holdout.jsonl
```

Capture uses only fictional text/context, never `expected` or `tags`; it calls
the production Router contract and records response usage. It creates a new file
exclusively and flushes each case. No database, business tools, or graph runs are
started. It does not supply end-to-end execution observations. Freeze the prompt
and model before the holdout call; the default split is dev. These commands have
not been run against a real provider as part of implementation.

The scorer never initializes the application, contacts a provider, or runs a
business tool. Capture predictions separately, then run from `backend`:

```powershell
python scripts/evaluate_intent_router.py --split dev --predictions predictions-dev.jsonl --output report-dev.json
python scripts/evaluate_intent_router.py --predictions predictions-holdout.jsonl --output report-holdout.json
```

Prediction row shape:

```json
{"id":"research-01","decision":{"schema_version":"1","primary_intent":"retrieve_sources","confidence":0.9,"tasks":[{"id":"t1","intent":"retrieve_sources","slots":{"query":"对比学习 时间序列异常检测"},"depends_on":[]}],"relation":"new","constraints":{"forbidden_actions":[],"notes":[]},"needs_clarification":false,"missing_slots":[],"questions":[]},"elapsed_ms":1234,"usage":{"total_tokens":456}}
```

A provider/schema failure is a row with `id` and `error`, and counts as a miss.
Missing predictions also count as misses; duplicate IDs or IDs outside the
selected split are errors. The scorer derives professional roles and task kinds
from the actions rather than trusting a model-supplied role label.

The report includes task/role exact accuracy, essential-slot accuracy,
clarification precision/recall, negative-constraint recall, failure cases,
confusions, known latency, and known token usage. Thresholds are 90%, 95%, 90%,
and 95% respectively for task/role accuracy, slots, clarification precision,
and clarification recall. `semantic_thresholds_passed` describes these routing
metrics only. Labelled prohibitions, task dependencies, and context relations
also have a separate `behavioral_checks_passed` gate and must all be preserved.
Neither gate is end-to-end acceptance. Essential-slot accuracy counts each
labelled top-level slot, and partial nested objects allow optional details.

Only independently captured integration observations may set
`execution_observation: {"actual_execution": true,
"executed_forbidden_action": false}`. Do not fabricate these fields from Router
labels or from an expected answer. Missing observations produce an `unknown`
safety result, never a zero-bypass pass. End-to-end success and PostgreSQL
recovery require independent integration evidence; offline fixtures do not
establish them. No live evaluator is run or enabled by this script.
