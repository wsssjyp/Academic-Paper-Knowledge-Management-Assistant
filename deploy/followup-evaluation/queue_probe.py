"""Real same-thread queue and idempotency, isolated user."""
import json,time
from pathlib import Path
from uuid import uuid4
import httpx
OUT=Path(__file__).resolve().parents[2]/'docs/testing/unified-followup-2026-11-02/queue.json'
c=httpx.Client(base_url='http://127.0.0.1:28880/api/v2',trust_env=False,timeout=60);r={'status':'running'}
def save():OUT.write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
def req(m,p,**kw):
 x=c.request(m,p,**kw);x.raise_for_status();return x.json()
with OUT.open('x',encoding='utf-8') as f:json.dump(r,f)
try:
 req('POST','/auth/register',json={'username':'queue_'+uuid4().hex[:12],'password':uuid4().hex})
 pid=req('POST','/workspaces',json={'name':'Queue isolated acceptance'})['id'];tid=req('POST','/threads',json={'project_id':pid,'title':'Serial queue'})['id']
 first={'goal':'只回复“队列第一条完成”。不要调用业务工具。','idempotency_key':str(uuid4())}
 a=req('POST',f'/threads/{tid}/runs',json=first);b=req('POST',f'/threads/{tid}/runs',json={'goal':'只回复“队列第二条完成”。不要调用业务工具。','idempotency_key':str(uuid4())});duplicate=req('POST',f'/threads/{tid}/runs',json=first)
 r.update(admissions=[a,b],idempotent=duplicate['id']==a['id']);save()
 end=time.monotonic()+240
 while time.monotonic()<end:
  a=req('GET',f"/runs/{a['id']}");b=req('GET',f"/runs/{b['id']}")
  if all(x['status'] not in {'queued','running'} for x in (a,b)):break
  time.sleep(1)
 r['results']=[a,b];r['checks']={'idempotency':r['idempotent'],'sequence_increases':a['queue_sequence']<b['queue_sequence'],'both_delivered':all(x['status']=='completed' and x.get('delivered') for x in (a,b)),'serial_delivery_order':bool(a.get('done_at') and b.get('done_at') and a['done_at']<=b['done_at'])};r['status']='passed' if all(r['checks'].values()) else 'not_passed'
except Exception as e:r.update(status='blocked',error=type(e).__name__+': '+str(e)[:500])
finally:save();c.close()
print(json.dumps({'status':r['status'],'checks':r.get('checks')}))
