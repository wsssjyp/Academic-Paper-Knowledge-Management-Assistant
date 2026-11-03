"""Real isolated HTTP budget stop/continuation cohorts; preserve every attempt."""
import json,time,sys
from pathlib import Path
from uuid import uuid4
import httpx
OUT=Path(__file__).resolve().parents[2]/'docs/testing/unified-followup-2026-11-02'/('budget-http-'+(sys.argv[1] if len(sys.argv)>1 else 'initial')+'.json')
client=httpx.Client(base_url='http://127.0.0.1:28880/api/v2',timeout=60,trust_env=False)
report={'status':'running','cohorts':[],'scope':'new isolated users, real HTTP/model/PG; costs unknown'}
def save():OUT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
def req(method,path,**kwargs):
 r=client.request(method,path,**kwargs);r.raise_for_status();return r.json()
def wait(rid):
 end=time.monotonic()+660
 while time.monotonic()<end:
  row=req('GET',f'/runs/{rid}')
  if row['status'] not in {'queued','running'} and (row['status']!='completed' or row.get('delivered')):return row
  time.sleep(2)
 return row
with OUT.open('x') as f:json.dump(report,f)
try:
 uid=req('POST','/auth/register',json={'username':'budget_'+uuid4().hex[:12],'password':uuid4().hex,'display_name':'Budget isolated acceptance'})['id']
 pid=req('POST','/workspaces',json={'name':'Budget isolated acceptance'})['id']
 for cap in (20000,500000):
  tid=req('POST','/threads',json={'project_id':pid,'title':f'Budget {cap}'})['id']
  payload={'goal':'请解释稠密检索与BM25检索的原理及区别，列出各自两个适用场景。不要检索文献，不要写文件。','budget':{'max_tokens':cap},'idempotency_key':str(uuid4()),'research_options':{'allow_external_search':False}}
  row=req('POST',f'/threads/{tid}/runs',json=payload)
  record={'cap':cap,'run_id':row['id'],'created':row};report['cohorts'].append(record);save()
  row=wait(row['id']);record['stopped_or_completed']=row;save()
  if cap==20000 and row['status']=='failed' and (row.get('state') or {}).get('error_detail',{}).get('budget'):
   stale=client.post(f"/runs/{row['id']}/retry",json={'checkpoint_id':'stale','budget':{'max_tokens':500000}})
   record['stale_checkpoint_status']=stale.status_code
   missing=client.post(f"/runs/{row['id']}/retry",json={})
   record['missing_explicit_raise_status']=missing.status_code
   state=req('GET',f'/threads/{tid}/state')
   record['thread_state_before_continue']=state
   checkpoint=row.get('checkpoint_id') or (row.get('state') or {}).get('checkpoint_id') or state.get('checkpoint_id')
   record['usable_checkpoint']=checkpoint
   response=client.post(f"/runs/{row['id']}/retry",json={'checkpoint_id':checkpoint,'budget':{'max_tokens':500000}})
   record['continue_http_status']=response.status_code;record['continue_response']=response.json();save()
   if response.is_success:
    record['same_root_run']=response.json()['id']==row['id'];record['after_continue']=wait(row['id']);save()
 record_checks=[]
 for c in report['cohorts']:
  row=c['stopped_or_completed'];detail=(row.get('state') or {}).get('error_detail',{})
  if c['cap']==20000:record_checks.append({'cap':20000,'accurate_stop':row['status']=='failed' and bool(detail.get('budget')),'checkpoint_preserved':bool(c.get('usable_checkpoint')),'explicit_continue_same_root':c.get('same_root_run') is True,'continued_completed':(c.get('after_continue') or {}).get('status')=='completed','stale_rejected':c.get('stale_checkpoint_status')==409})
  else:record_checks.append({'cap':500000,'completed_delivered':row['status']=='completed' and bool(row.get('delivered'))})
 report['checks']=record_checks;report['status']='finished'
except Exception as e:report.update(status='blocked',error=type(e).__name__+': '+str(e)[:500])
finally:save();client.close()
print(json.dumps({'status':report['status'],'checks':report.get('checks'),'error':report.get('error')},ensure_ascii=False))
