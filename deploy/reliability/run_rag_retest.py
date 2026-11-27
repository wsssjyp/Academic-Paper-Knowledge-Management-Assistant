"""Measure only the explicitly named disposable RAG stack, never application data."""
import hashlib
import json
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'paper-rag-retest-20261105'
DOCKER = r'D:\java\Docker\resources\bin\docker.exe'
COMPOSE = [str(Path(DOCKER).with_name('docker-compose.exe')), '-f',
    str(ROOT/'deploy/compose.concurrency.yml'), '-p', PROJECT]
OUTPUT = ROOT/'docs/testing/rag-concurrency-retest-2026-11-05.json'


def command(args, timeout=240):
    result = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, timeout=timeout,
        encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError(f'Isolated command failed ({result.returncode})')
    return result.stdout


def owned(service):
    ids = command([*COMPOSE, 'ps', '-q', service]).split()
    if len(ids) != 1:
        raise RuntimeError(f'Expected exactly one test {service}')
    data = json.loads(command([DOCKER, 'inspect', ids[0]]))[0]
    labels = data['Config']['Labels']
    if (labels.get('com.docker.compose.project') != PROJECT
            or labels.get('com.docker.compose.service') != service):
        raise RuntimeError('Container ownership check failed')
    return ids[0]


def main():
    if OUTPUT.exists():
        raise RuntimeError('Preserve previous results; choose a new output name before rerunning')
    services = {service:owned(service) for service in ('api', 'mcp-tools', 'postgres', 'redis', 'qdrant', 'embedding')}
    report = {'project':PROJECT, 'started_at_utc':datetime.now(timezone.utc).isoformat(),
        'docker':json.loads(command([DOCKER, 'info', '--format',
            '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"version":"{{.ServerVersion}}"}'])),
        'git_base':command(['git', 'rev-parse', '--short', 'HEAD']).strip(),
        'source_sha256':{str(path):hashlib.sha256((ROOT/path).read_bytes()).hexdigest() for path in
            [Path('backend/app/mcp_tools/server.py'), Path('backend/app/mcp_tools/business.py'),
             Path('backend/app/services/vector_store.py'), Path('backend/app/db.py')]},
        'phases':{}, 'docker_samples':[], 'sampling_errors':[]}
    stop = threading.Event()
    def sample():
        while not stop.is_set():
            try:
                rows = command([DOCKER, 'stats', '--no-stream', '--format', '{{json .}}', *services.values()], timeout=15)
                report['docker_samples'].append({'at_utc':datetime.now(timezone.utc).isoformat(),
                    'containers':[json.loads(line) for line in rows.splitlines() if line.strip()]})
            except Exception as exc:
                report['sampling_errors'].append(type(exc).__name__)
            stop.wait(2)
    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    def save():
        OUTPUT.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    def phase(name, action):
        print(f'Running {name}', flush=True)
        started = time.perf_counter()
        raw = command([*COMPOSE, 'run', '--rm', '-T', '--no-deps', 'probe',
            'python', '/acceptance/rag_retest.py', action])
        report['phases'][name] = json.loads(raw)
        report['phases'][name]['host_elapsed_seconds'] = round(time.perf_counter()-started, 3)
        save()
    try:
        phase('metadata', 'metadata')
        phase('round_1', 'measure')
        # Reset only this test MCP process so the second round does not inherit
        # outstanding timed-out work. Database/index fixtures remain identical.
        assert owned('mcp-tools') == services['mcp-tools']
        command([*COMPOSE, 'restart', 'mcp-tools'])
        phase('round_2', 'measure')
        report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    except Exception as exc:
        report['orchestration_error'] = str(exc)
        raise
    finally:
        stop.set()
        sampler.join(timeout=20)
        save()
        print(f'Saved {OUTPUT}', flush=True)


if __name__ == '__main__':
    main()
