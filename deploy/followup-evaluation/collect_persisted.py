"""Final bounded persisted diagnostics and root-ledger cost evidence."""
import asyncio,json,hashlib
from pathlib import Path
from sqlalchemy import select
from app.db import session_scope,close_db
from app.models.orm import Run,RunBudgetCall
from app.models.structured_memory import StructuredMemoryEntry
from app.agent.resources import agent_resources
from app.config import settings
OUT=Path('/evaluation-output')
async def main():
 assert settings.postgres_url.endswith('/followup_acceptance')
 report=json.loads((OUT/'live-final18-ready.json').read_text(encoding='utf-8'))
 assert report['status']!='running'
 ids=[r['run']['id'] for r in report['runs'] if r.get('run')]
 writer=json.loads((OUT/'writing-chain-authorized.json').read_text(encoding='utf-8'));ids.append(writer['writing_run']['id'])
 await agent_resources.initialize();result={'scope':'read only persisted isolated runs and actual root ledger, no reexecution','runs':[]}
 async with session_scope() as db:
  for rid in ids:
   run=await db.get(Run,rid)
   saved=await agent_resources.checkpointer.aget_tuple({'configurable':{'thread_id':run.thread_id,'checkpoint_ns':'','graph_version':'agent-state-v1'}})
   state=saved.checkpoint.get('channel_values',{}) if saved else {}
   calls=list(await db.scalars(select(RunBudgetCall).where(RunBudgetCall.root_run_id==rid)))
   result['runs'].append({'run_id':rid,'status':run.status,'intent':state.get('intent_state'),'collaboration_outcome':(state.get('final_answer') or {}).get('collaboration_outcome'),'validation':state.get('validation'),'ledger':[{'id':c.id,'payload':c.payload} for c in calls],'root_budget_state':run.state_json.get('root_budget_state'),'receipts':[{'tool_name':x.get('tool_name'),'status':x.get('status'),'error_detail':x.get('error_detail'),'evidence_ids':x.get('evidence_ids')} for x in state.get('receipts',[])]})
  entries=list(await db.scalars(select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id==report['user_id'],StructuredMemoryEntry.project_id==report['project_id'])))
  result['background_memory']=[{'id':e.id,'status':e.status,'content':e.content,'evidence_ids':e.evidence_ids} for e in entries if '杉木-731' in e.content]
  result['memory_goal_persisted']=any(e['status']=='active' for e in result['background_memory'])
 result['background_ingestion_usage']=None;result['embedding_usage']=None;result['known_pricing']=False;result['money_cost']=None
 p=OUT/'persisted-diagnostics.json'
 with p.open('x',encoding='utf-8') as f:json.dump(result,f,ensure_ascii=False,indent=2,default=str)
 print(json.dumps({'runs':len(result['runs']),'memory_goal_persisted':result['memory_goal_persisted']}))
 await agent_resources.close();await close_db()
asyncio.run(main())
