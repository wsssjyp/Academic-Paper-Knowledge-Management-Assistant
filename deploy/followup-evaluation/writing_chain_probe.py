"""Isolated model writing, explicit candidate acceptance and deterministic compilation."""
import json,time,hashlib
from pathlib import Path
from uuid import uuid4
import httpx
OUT=Path(__file__).resolve().parents[2]/'docs/testing/unified-followup-2026-11-02/writing-chain-authorized.json'
r={'status':'running','checks':[]};c=httpx.Client(base_url='http://127.0.0.1:28880/api/v2',trust_env=False,timeout=60)
def save():OUT.write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
def req(m,p,**kw):
 x=c.request(m,p,**kw);x.raise_for_status();return x.json()
def poll(id,timeout=660):
 end=time.monotonic()+timeout
 while time.monotonic()<end:
  row=req('GET',f'/runs/{id}')
  if row['status'] not in {'queued','running'} and (row['status']!='completed' or row.get('delivered')):return row
  time.sleep(2)
 return row
with OUT.open('x',encoding='utf-8') as f:json.dump(r,f)
try:
 req('POST','/auth/register',json={'username':'writechain_'+uuid4().hex[:12],'password':uuid4().hex,'display_name':'Writing chain isolated acceptance'})
 p=req('POST','/workspaces',json={'name':'Writing chain isolated acceptance'});pid=p['id'];route=f'/workspaces/{pid}';r['project_id']=pid
 d=req('GET',route+'/draft')
 source=chr(10).join([chr(92)+'documentclass[UTF8,fontset=fandol]{ctexart}',chr(92)+'begin{document}','隔离验收初稿。',chr(92)+'end{document}',''])
 d=req('PUT',route+'/draft',json={'base_revision':d['revision'],'files':{'main.tex':source},'main_file':'main.tex'})
 accepted=req('POST',route+'/draft/accept',json={'base_revision':d['revision'],'base_version_id':d['base_version_id']});r['initial_draft_accepted']=accepted
 d=req('GET',route+'/draft');tid=req('POST','/threads',json={'project_id':pid,'title':'Writing acceptance chain'})['id']
 run=req('POST',f'/threads/{tid}/runs',json={'goal':'请在main.tex中把文内初稿改写为一个简短中文段落，明确说明“这是隔离验收的合成段落，不含真实实验结论”。保留可编译的ctexart完整文档。请委派写作角色，审核后保存候选供审阅。不要检索，不要编译，不得直接接受正式正文。','task_type':'writing','target_path':'main.tex','target_range':{'start_line':1,'end_line':4},'draft_revision':d['revision'],'idempotency_key':str(uuid4()),'research_options':{'allow_external_search':False}})
 r['writing_run']=poll(run['id']);save()
 if r['writing_run']['status']=='waiting_for_approval' and (r['writing_run'].get('state') or {}).get('interrupt',{}).get('type')=='workspace_authorization':
  state=req('GET',f'/threads/{tid}/state');interrupt=r['writing_run']['state']['interrupt']
  r['authorization_resume']=req('POST',f"/runs/{run['id']}/resume",json={'type':'workspace_authorization','approved':True,'checkpoint_id':state['checkpoint_id'],'interrupt_id':interrupt['interrupt_id']},timeout=700);save()
  r['writing_run']=poll(run['id']);save()
 candidates=req('GET',route+'/candidates');r['candidates']=candidates;save()
 candidates=candidates if isinstance(candidates,list) else candidates.get('items',[])
 pending=[x for x in candidates if x.get('status')=='pending']
 if r['writing_run']['status']!='completed' or not pending:raise ValueError('Writing did not deliver a reviewable pending candidate')
 candidate=pending[-1];text=candidate.get('content','')
 if text and ('隔离验收' not in text or '实验结论' not in text):raise ValueError('Candidate does not satisfy frozen factual disclaimer')
 d=req('GET',route+'/draft');merged=req('POST',route+'/draft/merge-candidate',json={'base_revision':d['revision'],'candidate_id':candidate['id']});r['merged_draft']=merged;save()
 d=req('GET',route+'/draft')
 body=''.join(d.get('files',{}).values())
 if '隔离验收' not in body or '实验结论' not in body:raise ValueError('Reviewed merged draft missing disclaimer')
 r['accepted_candidate']=req('POST',route+'/draft/accept',json={'base_revision':d['revision'],'base_version_id':d['base_version_id']});save()
 d=req('GET',route+'/draft')
 compile=req('POST',route+'/compilations',json={'draft_revision':d['revision'],'main_file':'main.tex','idempotency_key':str(uuid4()),'confirmed':True})
 r['compile_run']=poll(compile['id'],180)
 assert r['compile_run']['status']=='completed' and (r['compile_run'].get('output') or {}).get('compile',{}).get('exit_code')==0
 r['status']='passed'
except Exception as e:r.update(status='not_passed',error=type(e).__name__+': '+str(e)[:900])
finally:
 try:r['sandbox_cleanup']=req('POST','/sandbox/recycle')
 except Exception as e:r['cleanup_error']=type(e).__name__
 save();c.close()
print(json.dumps({'status':r['status'],'error':r.get('error')},ensure_ascii=False))
