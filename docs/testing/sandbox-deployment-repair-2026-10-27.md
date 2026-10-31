# Docker sandbox deployment repair — 2026-10-27

## Observed failure

The application returned `Workspace mount outside persistent storage` before
paper compilation. The running backend used `SANDBOX_ENABLED=True`, but
`SANDBOX_USER_ENABLED` was false. Its sandbox root resolved to
`/app/workspace_storage`, while project files were mounted at
`/data/workspaces/projects`. The management URL used container loopback, and
the backend was not attached to the sandbox control network.

## Applied deployment configuration

Reused the existing `paper-assistant_workspaces_storage` volume and the running
OpenSandbox server. No source rebuild, database migration, or project-file
migration was performed.

Applied `deploy/compose.sandbox-app.yml` alongside `docker-compose.yml`:

- Both sandbox flags are true; the persistent user manager is selected.
- Backend and MCP use the same absolute storage path as the existing server:
  `/var/lib/docker/volumes/paper-assistant_workspaces_storage/_data`.
- Project storage is the `projects` subdirectory of that root.
- Backend uses `http://sandbox-server:8090`, server proxy, and the existing
  `paper-sandbox-control` network.
- Execution image is the existing
  `paper-assistant-sandbox:compile-ready-20261025`.
- Existing MCP and sandbox credentials were reused without recording their
  values in this repository.

Private configuration, previous container specifications, and a workspace tar
backup are stored outside the repository in
`C:/Users/easter/.codex/private/paper-assistant-sandbox/`.

## Recreate these application containers

Run from the repository root, using the saved private configuration:

```powershell
docker compose --env-file C:/Users/easter/.codex/private/paper-assistant-sandbox/sandbox.env -f docker-compose.yml -f deploy/compose.sandbox-app.yml up -d --no-deps --no-build backend mcp-tools
docker exec paper-assistant-nginx nginx -s reload
```

This command assumes the existing database, Redis, Qdrant, sandbox server, and
control network are already running. Keep the overlay and private env file in
future application recreation commands. Using only the base Compose file
restores the mismatched paths. Reload Nginx after backend recreation so its
upstream resolves the current container address.

The path above describes this machine's existing Docker volume; another host
must inspect its own volume and server whitelist before adopting it.

## Verification

- No active runs were present before recreation; existing runs were terminal.
- Merged Compose configuration passed `config --quiet`.
- Backend and MCP health checks passed after recreation.
- `http://localhost:8080/api/v2/health` returned HTTP 200 through Nginx.
- Workspace files before and after recreation: 229 files, 369944128 bytes.
  Their aggregate relative-path/content SHA-256 was unchanged:
  `87d25ec1d8109e725ed40271a541cb9e4b14f50f968b22abeeec226d25bbe96f`.
- Configured workspace resolves within the configured sandbox storage root.
- Authenticated SDK access to the real management server passed.
- The application's manifest validator accepted isolated verification mounts.
- A real sandbox using 1 CPU / 1 GiB passed the `paper-offline-v1` probe and
  compiled a Chinese `ctexart` document with XeLaTeX, producing a 5599-byte PDF.
- The verification sandbox was killed and its own temporary workspace removed.

The verification used independent temporary files and did not replay the user's
failed Run. It establishes deployment connectivity, mounts, isolation probe and
native compilation; it does not replace application authorization, model-driven
compilation, school-template or complete lifecycle acceptance. No project phase
has been marked complete.
