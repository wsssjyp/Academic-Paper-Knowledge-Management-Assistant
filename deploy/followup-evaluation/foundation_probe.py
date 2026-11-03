"""Real memory governance and manual context/history probes, independent user."""
import importlib.util,json,subprocess
from pathlib import Path
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('old',ROOT/'deploy/unified-evaluation/live_probe.py');old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
old.BASE='http://127.0.0.1:28880';old.OUT=ROOT/'docs/testing/unified-followup-2026-11-02'
target=old.OUT/'live-foundation.json'
with target.open('x',encoding='utf-8') as f:f.write('{}')
p=old.Probe('foundation')
try:
 p.setup();p.memory();tid=p.thread()
 seeded=subprocess.run([r'D:\java\Docker\resources\bin\docker.exe','exec','paper-followup-evaluation-20261102-api-1','python','/followup/context_seed.py',p.uid,tid],capture_output=True,text=True,encoding='utf-8',timeout=90)
 p.data['seed']={'exit_code':seeded.returncode,'stdout':seeded.stdout[-1500:],'stderr':seeded.stderr[-1500:]};p.save()
 if seeded.returncode==0:
  ctx=p.compact(tid,'context_long')
  summary=ctx.get('summary') or {}
  p.check('context:constraints_preserved','8GB' in json.dumps(summary) and '42' in json.dumps(summary))
  refs=summary.get('sources',[])
  if refs:
   read=p.req('GET',f'/threads/{tid}/context/read',params={'reference':refs[0]['reference']});p.check('context:original_read_verified',read.get('verified') is True)
 current=p.req('GET',f'/memory/entries/{p.memory_id}')
 p.req('POST',f'/memory/entries/{p.memory_id}/forget',json={'base_revision':current['revision'],'idempotency_key':str(uuid4())})
 recalled=p.req('POST','/memory/search',json={'project_id':p.pid,'query':'实验显存和随机种子'})
 p.check('memory:forgotten_excluded',all(e['id']!=p.memory_id for e in recalled['entries']))
 p.data['restart_fixture']={'thread_id':tid,'memory_id':p.memory_id,'messages':p.req('GET',f'/threads/{tid}/messages')}
 p.data['status']='finished';p.save()
except Exception as e:p.data['status']='blocked';p.data['error']=type(e).__name__+': '+str(e)[:900];p.save()
finally:p.client.close()
