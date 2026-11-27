"""Benchmark RabbitMQ ingestion on the README workload, with fresh stacks."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
DOCKER = os.environ.get('PERFREL_DOCKER', r'D:\java\Docker\resources\bin\docker.exe')
COMPOSE = os.environ.get('PERFREL_COMPOSE', str(Path(DOCKER).with_name('docker-compose.exe')))


def command(args, timeout=120):
    value = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout)
    if value.returncode:
        raise RuntimeError(f'{args[:3]}: {value.stderr[-3000:]}')
    return value.stdout


def main(work: Path, output: Path, resume=False):
    if resume:
        report = json.loads(output.read_text(encoding='utf-8'))
        owner = report['owner']
        report.setdefault('previous_errors', []).append(report.pop('error', None))
    else:
        assert not work.exists() and not output.exists(), 'Preserve earlier evidence; use fresh paths'
        work.mkdir(parents=True)
        shutil.copytree(ROOT/'test-results/ingestion-ab-2026-11-05/samples', work/'samples')
        owner = uuid4().hex[:10]
        report = {'started_at_utc':datetime.now(timezone.utc).isoformat(), 'owner':owner,
        'transport':'rabbitmq',
        'docker':json.loads(command([DOCKER,'info','--format','{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}'])),
        'cases':{}, 'cleanup':[]}
    sources = ['backend/app/services/'+name+'.py' for name in ('ingestion','mineru','paper_worker',
        'task_dispatch','parser_resources','parser_observability','vector_store')]
    sources += ['deploy/reliability/rabbitmq_ingestion_probe.py','deploy/reliability/ingestion_ab_fixture.py']
    hashes = {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in sources}
    if resume:
        assert hashes == report['source_sha256'], 'Benchmark source changed; use a fresh comparison'
    report['source_sha256'] = hashes
    cases = [('wait-rabbit-1',30), ('wait-rabbit-2',30), ('fast-rabbit',0)]

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')

    for case, delay in cases:
        if case in report['cases']:
            assert report['cases'][case].get('passed'), 'Failed workload evidence must be preserved; use fresh paths'
            print(f'Keeping completed evidence: {case}', flush=True)
            continue
        project = f'paper-queue-perf-{owner}-{case}'
        assert not command([DOCKER,'ps','-a','--filter',f'label=com.docker.compose.project={project}','--format','{{.ID}}']).strip()
        models = f'{project}-models'
        environment = {'RABBITMQ_URL':'amqp://bench:bench-only@rabbitmq:5672/bench'}
        config = work/f'{case}.compose.json'
        config.write_text(json.dumps({'services':{
            'rabbitmq':{'image':'rabbitmq:4.4.0-management',
                'environment':{'RABBITMQ_DEFAULT_USER':'bench','RABBITMQ_DEFAULT_PASS':'bench-only',
                               'RABBITMQ_DEFAULT_VHOST':'bench'}, 'tmpfs':['/var/lib/rabbitmq'],
                'healthcheck':{'test':['CMD','rabbitmq-diagnostics','-q','check_port_connectivity'],
                              'interval':'2s','timeout':'5s','retries':30}},
            'probe':{'environment':{**environment, 'AB_CASE':case,
                    'AB_REMOTE_DELAY':str(delay),'AB_MODELS_HOST':models},
                'volumes':[f'{work.as_posix()}:/ab']}}},indent=2),encoding='utf-8')
        compose = [COMPOSE,'-f',str(ROOT/'deploy/compose.concurrency.yml'),'-f',str(config),'-p',project]
        print(f'Starting {case}: transport=rabbitmq, remote={delay}s',flush=True)
        fixture_started = False
        try:
            services = ['bootstrap','embedding','redis','rabbitmq']
            command([*compose,'up','-d',*services],timeout=180)
            bootstrap = command([*compose,'ps','-a','-q','bootstrap']).strip()
            assert bootstrap and int(command([DOCKER,'wait',bootstrap])) == 0, 'Bootstrap failed'
            deadline = time.monotonic()+90
            while True:
                broker = command([*compose,'ps','-a','-q','rabbitmq']).strip()
                state = command([DOCKER,'inspect',broker,'--format','{{.State.Health.Status}}']).strip()
                if state == 'healthy':
                    break
                assert time.monotonic() < deadline, 'Test RabbitMQ did not become healthy'
                assert command([DOCKER,'inspect',broker,'--format','{{.State.Running}}']).strip() == 'true', 'Test RabbitMQ exited during startup'
                time.sleep(1)
            command([*compose,'run','--rm','-d','--no-deps','--name',models,'probe',
                     'python','/acceptance/ingestion_ab_fixture.py'])
            fixture_started = True
            with (work/f'{case}.stdout.log').open('w',encoding='utf-8') as stdout, (work/f'{case}.stderr.log').open('w',encoding='utf-8') as stderr:
                value = subprocess.run([*compose,'run','--rm','-T','probe','python','/acceptance/rabbitmq_ingestion_probe.py'],
                                       cwd=ROOT,stdout=stdout,stderr=stderr,timeout=720)
            raw = work/f'{case}.json'
            if raw.exists():
                report['cases'][case] = json.loads(raw.read_text(encoding='utf-8'))
            save()
            assert value.returncode == 0, f'{case} failed; inspect raw logs'
            print(f"Finished {case}: {report['cases'][case]['elapsed_seconds']} seconds",flush=True)
        except Exception as exc:
            report['error'] = str(exc)
            (work/f'{case}.stack.log').write_text(command([*compose,'logs','--no-color','--tail','80']),encoding='utf-8')
            save()
            raise
        finally:
            if fixture_started:
                info = json.loads(command([DOCKER,'inspect',models]))[0]
                assert info['Config']['Labels']['com.docker.compose.project'] == project
                (work/f'{case}.models.log').write_text(command([DOCKER,'logs',models]),encoding='utf-8')
                command([DOCKER,'rm','--force',models])
            command([*compose,'down','--volumes','--remove-orphans'],timeout=120)
            remaining = command([DOCKER,'ps','-a','--filter',f'label=com.docker.compose.project={project}','--format','{{.ID}}']).split()
            report['cleanup'].append({'project':project,'remaining_containers':remaining})
            save()
            assert not remaining
    values = list(report['cases'].values())
    for key in ('fixtures','full_text_hashes','chunk_counts','chunk_payload_hashes'):
        assert all(value[key] == values[0][key] for value in values), key
    report.update(all_outputs_equal=True, finished_at_utc=datetime.now(timezone.utc).isoformat())
    save()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--resume',action='store_true',help='Keep completed cases if workload source hashes still match')
    args = parser.parse_args()
    main(args.work.resolve(), args.output.resolve(), args.resume)
