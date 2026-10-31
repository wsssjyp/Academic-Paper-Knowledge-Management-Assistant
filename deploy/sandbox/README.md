# Offline execution image and phase 23 deployment

## Phase 24 acceptance update (2026-10-17)

Real isolated results are recorded in
`docs/testing/phase24-acceptance-2026-10-17.md`. The overall gate is **not passed**:
the application compilation Run lacks its durable authorization record, and a
transport-recovery replacement hit a Docker Desktop port conflict. Keep normal
application `SANDBOX_USER_ENABLED=false`; passing native SDK compilation alone
does not certify the application button or school templates.

The manual PDF compilation button has subsequently been removed at the user's
request. Historical PDFs and logs remain readable. This removes the broken UI
entry point; it does not fix durable compilation authorization in the backend.
The shared workspace panel offers explicit preparation after recycling. If
reconciliation retains operations, the UI reports an unknown outcome requiring
operator review; it does not replay commands or clear capacity reservations.

For Docker Desktop set `SANDBOX_DOCKER_DESKTOP=true` in the private control-plane
env file. The generated config binds execd ports to `127.0.0.1` and reaches them
from the server container via `host.docker.internal`; binding `172.17.0.1` is not
supported by the tested Desktop host. Native Linux keeps the private bridge
default. SDK commands use quoted shell text for execd 1.1.0 compatibility; native
argv requests returned 400 in real validation. The runner permits read-only
TeX/font caches while retaining task-specific workspace read/write restrictions.

New opt-in acceptance entry points:

- `backend/tests/test_phase24_postgres.py`: set `PHASE24_POSTGRES_TEST_URL` to the
  dedicated loopback `phase24_acceptance` database, then run pytest. The tests
  own UUID schemas and refuse other database names.
- `deploy/compose.phase24-acceptance.yml`: isolated API/MCP/Redis/Qdrant deployment
  using the existing backend dependency image and read-only current source.
  Prerequisites are the private sandbox env file, `paper-phase24-acceptance`
  Docker network and dedicated `paper-phase24-acceptance-postgres` container;
  it never mounts application data volumes. API port is 18024.
- `deploy/sandbox/phase24_acceptance.py`: run in that isolated Linux backend with
  its configured Postgres Store and shared absolute host root. Copy the sibling
  `acceptance.py` too, or mount the repository. `--idle-seconds 905` measures real
  idle reclamation; without it the report records that check as not run.
- `deploy/sandbox/phase24_app_acceptance.py --confirm-isolated --output <private-json>`:
  real HTTP/auth/shared/instruction/compilation checks. `--metadata-only` excludes
  sandbox creation. `--chat-only` makes two real-model root Runs and inspects the
  durable child task, events and checkpoint history. No HTTP mocks are used.
- `web/playwright.phase24-live.config.ts`: run with `PHASE24_LIVE_ACCEPTANCE=1`
  and a separately running isolated web dev server on 13024, proxying to 18024.
  This configuration does not start the normal 3000 application server.
- `phase24_transport_acceptance.py`: controlled, operator-coordinated pause of
  the dedicated test control service; preserves unknown results and never
  automatically replays commands. Its report retains subsequent creation errors.

The phase-23 documentation and 2 GiB script below remain historical baseline
checks, not substitutes for Phase 24's 1 GiB and application-chain acceptance.

Build `paper-offline-v1` from this directory, using a separately installed
`opensandbox-server==1.1.1` control plane. Configure the backend image by immutable
digest. The server host and backend must share the SAME absolute persistent path
(`sandbox_storage_root`); no path translation is silently inferred.
`server.toml` uses the exact configuration keys shipped in the 1.1.1 wheel;
replace its API key and storage path. It forces no-new-privileges, drops dangerous
capabilities and sets a container PID limit of 128. Keep the management listener
and mapped execd ports private. Never use the placeholder key in deployment.

Provision candidate directories owned by uid/gid 1000 before use. Inputs/formal
mounts are read-only. Do not expose Docker socket or service credentials to a
sandbox. The backend connects only to the management origin and forces SDK
command uid/gid 1000; root execd filesystem endpoints are never used. The
root-owned runner installs no_new_privs and an inherited seccomp filter denying
network and namespace/ptrace interfaces before dispatching any user command.
It also installs Landlock ABI 3 write/rename/truncate rules allowing writes only
under `/workspace/candidate`; `/tmp` and `/dev/shm` are not writable exceptions.
The sole device exception permits WRITE_FILE on verified `/dev/null` (character
device major 1, minor 3), solely to discard subprocess output; no persistent file
or metadata mutation is permitted by this exception.
Filesystem metadata mutation syscalls are blocked by seccomp. Linux kernel 6.2+
with Landlock enabled is required; unsupported architectures/kernels fail closed.
Failure to load either policy or to execute as uid 1000 rejects preparation.

Postgres Store is mandatory. Session advisory capacity locking includes warm
instances and persisted uncertain creation reservations. Each complete task
holds the workspace user execution lock. Successful tasks destroy their instance
to eliminate detached processes; persistent candidate files remain mounted next
time. Prewarm retains at most one user/project-specific unused instance. Idle
warm instances are swept on preparation; server lifetime bounds leftovers.

If creation outcome or kill outcome is unknown, the persisted quarantine blocks
new capacity until an operator reconciles the operation ID against server state.
Never clear uncertain reservations or replay unknown commands automatically.
The explicit project reconciliation endpoint can match operation metadata and
confirmed terminal Run state before killing stale instances. Unmatched uncertain
creation reservations and live/unknown Runs remain retained for operator review.

Phase 19 runner-only acceptance has been recorded separately in the project
testing logs. Complete Server/SDK/TeX/isolation/lifecycle acceptance is still
required before enabling the feature; runner tests do not certify that chain.

## Phase 23: Docker Desktop / WSL2

Use the independent `deploy/compose.sandbox.yml`. It pins SDK/Server 1.1.1 and
execd 1.1.0; application state remains in Postgres. The control plane keeps its
own metadata in the separate `sandbox_control` volume. Management is published
only on localhost:8090. Execd ports 40000–40120 bind only to the private Docker
bridge (default 172.17.0.1); use `docker network inspect bridge` to verify that
address. SDK clients use Server proxy. Containers join `paper-sandbox-control`;
the application overlay uses this private network rather than the host port.

Create a private env file outside Git containing:

```text
SANDBOX_API_KEY=<at least 32 random characters>
SANDBOX_STORAGE_ROOT=<dedicated real absolute Linux path>
SANDBOX_BRIDGE_IP=172.17.0.1
SANDBOX_ENABLED=false
SANDBOX_USER_ENABLED=false
SANDBOX_DOCKER_DESKTOP=true
```

On Docker Desktop a Windows directory may appear to the daemon as
`/run/desktop/mnt/host/d/...`; verify the actual bind with Docker inspect.
Do not use a Windows `D:\...` string as the Server whitelist. Backend, MCP and
Server must mount the same persistent directory at that identical Linux path.
The applications use its `projects` subdirectory. Do not copy existing project
data until backups and hashes have been verified.

From the repository root (replace the private env-file path):

```powershell
docker compose --env-file D:/private/sandbox.env -f deploy/compose.sandbox.yml build
docker compose --env-file D:/private/sandbox.env -f deploy/compose.sandbox.yml up -d sandbox-server
```

The first image contains approximately 484 MB of compressed TeX/analysis
packages; reserve adequate disk space and a reliable download connection. The
execution image bootstraps CA trust from the Debian-based Python image and
keeps TLS verification enabled. The Server build uses a persistent pip cache,
120-second read timeout and two retries. A failed build is not acceptance.

Use an explicitly isolated path containing both `phase23` and `acceptance` for
real validation. Set `PHASE23_SANDBOX_API_URL=http://127.0.0.1:8090`,
`PHASE23_SANDBOX_API_KEY`, `PHASE23_SANDBOX_STORAGE_ROOT` and optionally
`PHASE23_SANDBOX_IMAGE=paper-assistant-sandbox:23`, then run:

```powershell
python deploy/sandbox/acceptance.py --output D:/private/phase23-acceptance.json
```

The script creates only UUID-tagged acceptance directories and containers,
tests actual kernel policies and `.tex + .bib + PNG` compilation, checks PDF
and source output, kills timed-out/cancelled instances, confirms destruction
and tests persistence using a new instance. Any failed or uncertain cleanup
exits nonzero; reconcile tagged instances before retrying. It never enables
application execution. It also does not certify a school template or the
application UI/queue/SDK end-to-end chain.

## Preserving existing workspaces

Stop the application API/workers before copying a working directory. Keep
database and filesystem backups together. `backup_workspace.py` copies only
regular files/directories to a NEW destination, compares SHA-256 manifests
before/after copying, and never overwrites the source or an existing backup:

```text
python deploy/sandbox/backup_workspace.py <offline-source> <new-backup-directory>
```

It writes `<new-backup-directory>.manifest.json` beside the backup. Copy the
verified backup to the shared Linux root and compare manifests again before
switching. Provision candidate directories with uid/gid 1000. Keep original
application volumes for rollback. No automatic migration, pruning or clearing
of projects, conversations, notes, versions, materials or skills is performed.

After real acceptance and a verified data copy, apply the optional overlay
`docker-compose.yml + deploy/compose.sandbox-app.yml` using the same private
env file (also provide the existing MCP secret). This overrides workspace
paths and shares the directory read-only with MCP. The old `/data/workspaces`
named-volume mount is retained for rollback. Set `SANDBOX_ENABLED=true` only
after validation; the overlay defaults to false. Database release migration
is `0012_phase23_drafts`; keep `agent-state-v1` and existing histories.

For a separately validated Phase 24 deployment, both `SANDBOX_ENABLED=true` and
`SANDBOX_USER_ENABLED=true` are required in that deployment's private env file.
The overlay passes both flags explicitly; root application `.env` values such
as the existing MCP secret must also be supplied when using `--env-file`.
Phase 24 additionally requires migrations through `0014_phase24_subtasks`.
Do not enable these flags on the existing application until its data backup,
shared-path verification and acceptance are complete. Starting only
`compose.sandbox.yml` does not enable application execution or switch storage.

2026-10-16: Docker/WSL2 are available locally, but Server image dependency
download failed with a PyPI read timeout and the complete execution image was
not built. No real Server/SDK compilation or application storage switch has
been accepted. See `docs/phases/phase-23.md` for the current boundary.
