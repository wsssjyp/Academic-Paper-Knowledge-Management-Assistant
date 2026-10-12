# Phase 19 offline execution image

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

No container, protocol, database, network, privilege, resource or persistence
tests have been executed. These controls are implemented but must pass real
isolation acceptance before enabling the sandbox in deployment. The default
feature flag stays disabled; this document does not certify isolation.
