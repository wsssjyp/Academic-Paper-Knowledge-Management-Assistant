# Recent-feature real smoke checks

Small isolated HTTP/model/MCP/PostgreSQL/Redis/Qdrant checks, using synthetic users,
projects and one short text material. The Sandbox stays disabled. No application
volume, application migration, historical import or ordinary rollout is performed.
The launcher reads the configured provider credentials into the subprocess environment;
it never writes them to a Compose file or report. These probes call real providers.

From the repository root in PowerShell:

```powershell
python deploy/recent-smoke/launch.py up -d --build --wait
$env:PYTHONIOENCODING = 'utf-8'
python deploy/recent-smoke/probe.py

# Optional single diagnostic retry, explicitly raising only the isolated Run budget.
$env:SMOKE_AGENT_MAX_TOKENS = '100000'
python deploy/recent-smoke/launch.py up -d --no-deps --wait api
python deploy/recent-smoke/specialist_probe.py
Remove-Item Env:SMOKE_AGENT_MAX_TOKENS

python deploy/recent-smoke/launch.py down
```

The dedicated API binds to `127.0.0.1:28480`. The fixed Compose project owns its own
PostgreSQL/files/Qdrant volumes; `down` removes its containers and network and retains
these test volumes. Provider calls, vector initialization and background workers run
only while the stack is up. Repeated probes create new synthetic users.

The smoke image extends the existing local `paper-assistant-backend:latest` image
with the Markdown dependency required by current mounted source. It does not rebuild
or replace the ordinary application image. `bootstrap.py` migrates the dedicated
database to head and initializes paper and memory collections with real embeddings.

Scripts write JSON evidence under `docs/testing/`. The 2026-10-31 baseline, bounded
retry and diagnosis are explained in `docs/testing/recent-features-smoke-2026-10-31.md`.
Check failures are recorded individually so remaining checks can continue. The probes
exit nonzero if any check fails; JSON records separate partial success from end-to-end failure.
The diagnostic inspector reads only an explicitly supplied synthetic thread.
