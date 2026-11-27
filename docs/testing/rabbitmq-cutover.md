# RabbitMQ queue cutover

All paper and Run tasks use RabbitMQ; there is no Redis Streams adapter or transport selector. The base `docker-compose.yml` includes the broker and shared environment for backend and paper-worker; `compose.rabbitmq.yml` is a compatibility-only empty include. Set `RABBITMQ_PASSWORD` in the Compose root environment to a strong URL-safe value, such as a random 48-character hexadecimal string. The credential initializes an empty broker volume; editing the environment alone does not rotate an existing broker account. AMQP and management listeners stay on the Compose network. The single broker and volume provide restart durability, not high availability.

Existing Redis deployments need a stopped-producer/consumer maintenance window before installing this version. Remove obsolete transport/stream settings and configure RABBITMQ_URL. Older Redis-only software is required for an explicitly planned version rollback; this version cannot consume legacy Redis tasks. It does not replay or purge existing Redis data.

## v2 routing

The durable topic exchange is paper.tasks.v2. Each lane uses one exact binding and a fixed priority class:

| Routing key | Work queue | Concurrency | Dead-letter queue |
| --- | --- | ---: | --- |
| paper.parse.normal | paper.parse.normal.queue | 2 | paper.parse.dead.queue |
| paper.ingest.normal | paper.ingest.normal.queue | 1 | paper.ingest.dead.queue |
| agent.run.normal | agent.run.normal.queue | 6 | agent.run.dead.queue |
| agent.compile.normal | agent.compile.normal.queue | 1 | agent.compile.dead.queue |
| agent.context.low | agent.context.low.queue | 1 | agent.shared.dead.queue |

All work queues use paper.tasks.v2.dead with a fixed dead-letter routing key matching their work key. Exhausted transient ingestion failures and unknown external outcomes get a separate diagnostic via the PostgreSQL outbox through RabbitMQ. Application diagnostics include the dispatch ID for deduplication; they are not executable messages. Expected input failures and cancellation remain in PostgreSQL.

The paper-worker owns `paper_parse/paper` publication and recovery; the backend owns `run`. Neither publisher claims, postpones or cleans up the other lane. Database state, per-conversation ordering, execution locks, checkpoints and ingestion snapshots remain necessary with RabbitMQ. Run ACK follows committed admission, not completed model execution.

Only the alternate topic exchange paper.tasks.v2.unrouted binds agent.default.queue to #. Its consumer logs invalid envelopes and marks a valid, still-pending SQL dispatch as routing_blocked before ACK. The task remains in SQL. Fix the binding and then rearm that lane during maintenance. Do not treat a publisher confirm as evidence a work queue received the message. Alert on task_dispatch_unrouted even if the fallback consumer has already drained the broker queue.

For an existing v1 RabbitMQ installation, stop its producers and consumers and inspect pending SQL state before installing v2. Do not run v1 producers alongside v2 consumers or copy broker messages between versions.

## Cutover

1. Pause new uploads and Runs with ACCEPT_NEW_UPLOADS=false and ACCEPT_NEW_RUNS=false on the old release. Allow active processing to settle; inspect delayed retries and unknown external outcomes. Back up PostgreSQL and the uploads volume, then stop all old backend and paper-worker replicas. Apply Alembic through 0022_parser_pipeline. Preserve original PDF files, upload paths, stage snapshots, checkpoint data and the broker volume. Do not replay or purge legacy streams.
2. Start RabbitMQ and configure the same RABBITMQ_URL for backend and paper-worker. Before starting any workers, run python -m app.maintenance.task_dispatch all --rearm-stopped-workers in a one-off backend process. Paper rearming preserves each job's future retry time; it does not reconstruct missing parser evidence. Follow the bounded-parser inventory procedure for old unfinished parsers. Existing v2 paper queues with incompatible immutable capacity arguments require a separate inspected, drained maintenance procedure; never delete a queue containing ready or unacknowledged messages.
3. Start the new backend and paper-worker with admissions still paused. Both lanes now use RabbitMQ. Check consumers, outbox recovery, upload-file readability, Run/checkpoint/compilation recovery and isolated acceptance before reopening ordinary traffic.
4. A version rollback requires pausing admissions, stopping every affected producer and consumer, and deploying the chosen older release with its matching configuration under a separate recovery plan. This release has no in-process Redis transport rollback. Preserve schema, snapshots and broker data; do not use historical destructive maintenance scripts as transport rollback.

Run maintenance from the backend directory, or use `docker compose run --rm --no-deps backend python -m app.maintenance.task_dispatch ...` with the deployment's Compose files. The default command only inspects. Mutation requires `--rearm-stopped-workers` and an actual stopped-consumer maintenance window. Selectors: `paper` (both stages), `paper_parse`, `paper_ingest` (only ingestion), `run`, `all`. This resets pending SQL delivery, not consumed intents or dead-letter messages.

Use the maintenance command without the rearm flag for per-kind pending counts, oldest timestamps/ages, current publish failures, routing-blocked count and paper retry count. `/api/v2/health` preserves string statuses in `dependencies.rabbitmq/task_queue`; its top-level `task_queue` provides broker reachability, passive queue presence/ready depth/consumer count, dead-letter and fallback backlog, plus SQL outbox gauges. Unavailable broker/queues, missing work consumers, SQL probe failure or blocked/failing publication make readiness return 503 while liveness stays independent. Dead-letter/fallback depth is an alert, not a reason to block an otherwise operational application; a single failed task's diagnostic must not prevent startup. A failed broker does not remove the ability of task admission code to persist an accepted request; the outbox retries without a Redis fallback.

Each owning worker emits `task_queue_snapshot` every 30 seconds. Alert on missing consumers, dead-letter/unrouted messages, publish failures and SQL routing quarantine, including after fallback messages have drained. Pending age above `TASK_QUEUE_BACKLOG_WARNING_SECONDS` (default 900) warns separately because conversation ordering and scheduled retry are legitimate delays. `TASK_QUEUE_HEALTH_TIMEOUT_SECONDS` (default 3) bounds the broker probe. Passive probes never create, bind, purge or consume queues. Ready depth excludes in-flight messages; on the broker use `rabbitmqctl list_queues -p paper-assistant name messages_ready messages_unacknowledged consumers` for those. Investigate dead letters; do not blindly replay them. Broker dead-letter transfer uses its default strategy; SQL remains authoritative, and dead-letter diagnostics are not a zero-loss audit log.

Redis continues to provide SSE Pub/Sub wakeups, gateway/MinerU/service limits, circuits and optional checkpoint read caching. Stored SSE events remain in PostgreSQL. The Redis Streams task adapter has been deleted. RUN_EVENT_WAKEUP_CHANNEL independently configures the existing SSE Pub/Sub channel; its default remains agent_run:events:wakeup:v1. A previous custom Run stream prefix requires explicitly setting the matching wakeup channel during deployment.

Acceptance requires real PostgreSQL, RabbitMQ and Qdrant in an isolated environment. Pause RabbitMQ while uploading and creating an asynchronous Run; both should be accepted and dispatched when RabbitMQ returns. Kill the ingestion worker after PG commits while the vector index is unavailable; the restarted worker should reuse the snapshot and index only, without duplicate relations or vector points. Check malformed input, transient retry, deletion during processing, and retrieval after readiness. Redeliver identical Run messages and send later conversation entries first; the state machine should admit once and in order. Kill the worker on both sides of claim commit and after checkpointing. Verify approval/resumption, context compaction, budget continuation, SSE, and interrupted compilation or sandbox writes. Do not promote either lane until its acceptance passes.

## Upload volume readability after restart

1. In the isolated deployment, upload a fixture PDF and keep the returned `upload_id`. Make Qdrant unavailable for the ingestion worker after admission so the job reaches `index` with its prepared snapshot already persisted. Keep the outage brief so the job does not exhaust its retry budget.
2. From the backend container, run the following command before and after restarting the worker, with the **same upload ID and named upload volume**. Use the same Compose files as the deployment; do not recreate or remove the upload volume.

   ```sh
   docker compose exec -T backend python -m app.maintenance.verify_ingestion_files <upload_id> --require-stage index
   ```

   Both runs must exit 0 and report `original_pdf`, `parsed`, and `prepared` as `ok`. The verifier checks the original PDF against its PostgreSQL SHA-256 and validates the snapshot format and source identity using the worker's loader. An empty mount, missing or unreadable required file, mismatched source, corrupt snapshot or wrong stage exits nonzero. The command is read-only and does not retry jobs or call external providers.
3. Restore Qdrant. Verify that the same upload reaches `ready` and can be retrieved. The file probe establishes readability on the restarted worker; this final step separately establishes that indexing actually resumed.
