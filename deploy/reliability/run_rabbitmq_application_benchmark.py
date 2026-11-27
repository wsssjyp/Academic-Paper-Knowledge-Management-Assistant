"""Disposable RabbitMQ benchmark: actual Runs, README API load and faults."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from run_rabbitmq_ingestion_benchmark import ROOT, DOCKER, COMPOSE, command


def main(work, output):
    assert not work.exists() and not output.exists(), 'Use fresh evidence paths'
    work.mkdir(parents=True)
    owner = uuid4().hex[:10]
    report = {'owner':owner,'started_at_utc':datetime.now(timezone.utc).isoformat(),
        'workers_disabled_for_http_load':True,'cases':{},'cleanup':[]}
    report['docker'] = json.loads(command([DOCKER,'info','--format','{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}']))
    report['source_sha256'] = {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in (
        'deploy/reliability/queue_application_probe.py','deploy/reliability/performance_reliability.py',
        'backend/app/agent/runtime/core.py','backend/app/agent/runtime/run_manager.py',
        'backend/app/services/task_dispatch.py')}

    def save():
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

    for transport in ('rabbitmq',):
        project = f'paper-queue-api-{owner}-{transport}'
        env = {'RABBITMQ_URL':'amqp://bench:bench-only@rabbitmq:5672/bench'}
        config = work/f'{transport}.compose.json'
        config.write_text(json.dumps({'services':{
            **{name:{'environment':env} for name in ('bootstrap','api','mcp-tools','probe')},
            'rabbitmq':{'image':'rabbitmq:4.4.0-management',
                'environment':{'RABBITMQ_DEFAULT_USER':'bench','RABBITMQ_DEFAULT_PASS':'bench-only',
                               'RABBITMQ_DEFAULT_VHOST':'bench'},'tmpfs':['/var/lib/rabbitmq'],
                'healthcheck':{'test':['CMD','rabbitmq-diagnostics','-q','check_port_connectivity'],
                    'interval':'2s','timeout':'5s','retries':30}}}},indent=2),encoding='utf-8')
        compose = [COMPOSE,'-f',str(ROOT/'deploy/compose.concurrency.yml'),'-f',str(config),'-p',project]
        case = report['cases'][transport] = {'project':project,'phases':{},'faults':[]}

        def owned(service):
            ids = command([*compose,'ps','-a','-q',service]).split()
            assert len(ids) == 1
            metadata = json.loads(command([DOCKER,'inspect',ids[0]]))[0]
            assert metadata['Config']['Labels']['com.docker.compose.project'] == project
            assert metadata['Config']['Labels']['com.docker.compose.service'] == service
            return ids[0]

        def phase(name):
            print(f'{transport}: {name}',flush=True)
            began = time.perf_counter()
            value = subprocess.run([*compose,'run','--rm','-T','--no-deps','probe','python',
                '/acceptance/queue_application_probe.py',name],cwd=ROOT,capture_output=True,
                text=True,encoding='utf-8',errors='replace',timeout=360)
            (work/f'{transport}.{name}.stdout.log').write_text(value.stdout,encoding='utf-8')
            (work/f'{transport}.{name}.stderr.log').write_text(value.stderr,encoding='utf-8')
            assert value.returncode == 0, f'{transport}/{name} failed; inspect raw logs'
            case['phases'][name] = json.loads(value.stdout)
            case['phases'][name]['host_elapsed_seconds'] = round(time.perf_counter()-began,3)
            save()

        try:
            services = ['bootstrap','embedding','redis','rabbitmq']
            command([*compose,'up','-d',*services],timeout=180)
            assert int(command([DOCKER,'wait',owned('bootstrap')])) == 0
            deadline = time.monotonic()+90
            while command([DOCKER,'inspect',owned('rabbitmq'),'--format','{{.State.Health.Status}}']).strip() != 'healthy':
                assert time.monotonic() < deadline
                time.sleep(1)
            # No HTTP admission backlog exists while real consumers execute these Runs.
            phase('execution')
            command([*compose,'up','-d','api','mcp-tools'],timeout=120)
            phase('prepare')
            phase('load')
            phase('baseline')
            api, mcp = owned('api'), owned('mcp-tools')
            begin = time.perf_counter()
            command([DOCKER,'kill',api,mcp])
            command([DOCKER,'start',api,mcp])
            phase('recovery')
            case['faults'].append({'name':'api_mcp_hard_restart','checks_seconds':round(time.perf_counter()-begin,3)})
            redis = owned('redis')
            command([DOCKER,'stop',redis])
            phase('redis_down')
            command([DOCKER,'start',redis])
            phase('redis_up')
            rabbit = owned('rabbitmq')
            command([DOCKER,'exec',rabbit,'rabbitmqctl','stop_app'])
            phase('broker_down')
            command([DOCKER,'exec',rabbit,'rabbitmqctl','start_app'])
            command([DOCKER,'exec',rabbit,'rabbitmq-diagnostics','-q','check_port_connectivity'])
            phase('broker_up')
            phase('rag')
        except Exception as exc:
            report['error'] = str(exc)
            raise
        finally:
            (work/f'{transport}.stack.log').write_text(command([*compose,'logs','--no-color','--tail','100']),encoding='utf-8')
            command([*compose,'down','--volumes','--remove-orphans'],timeout=120)
            remaining = command([DOCKER,'ps','-a','--filter',f'label=com.docker.compose.project={project}','--format','{{.ID}}']).split()
            report['cleanup'].append({'project':project,'remaining_containers':remaining})
            save()
            assert not remaining
    report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    save()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    main(args.work.resolve(),args.output.resolve())
