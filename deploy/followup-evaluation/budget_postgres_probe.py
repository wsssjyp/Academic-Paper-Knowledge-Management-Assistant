"""Real isolated PostgreSQL budget transactions; no provider calls."""
import asyncio,json
from pathlib import Path
from uuid import uuid4
from sqlalchemy import select,func,text
from app.config import settings
from app.db import session_scope,close_db
from app.models.orm import User,Thread,Run,RunBudgetCall
from app.agent.budget.ledger import Ledger
from app.reliability.errors import BudgetExceeded,ReliabilityError
OUT=Path('/evaluation-output/budget-postgres.json')
async def main():
 assert settings.postgres_url.endswith('/followup_acceptance')
 with OUT.open('x') as f: json.dump({'status':'running'},f)
 checks=[]
 async def check(name,fn):
  try: detail=await fn();checks.append({'name':name,'passed':True,'detail':detail})
  except Exception as e: checks.append({'name':name,'passed':False,'error':type(e).__name__+': '+str(e)[:600]})
  OUT.write_text(json.dumps({'checks':checks,'status':'running'},indent=2))
 uid,tid,rid=[str(uuid4()) for _ in range(3)]
 policy={'version':'model-budget-v1','models':{'answer':{'pricing':None}},'limits':{'max_tokens':200,'max_cost':None,'max_time_ms':600000,'max_iterations':3,'max_tool_calls':64}}
 async with session_scope() as db:
  db.add(User(id=uid,display_name='Budget isolated SQL probe'));await db.flush()
  db.add(Thread(id=tid,user_id=uid,title='Budget isolated SQL probe'));await db.flush()
  db.add(Run(id=rid,thread_id=tid,user_id=uid,status='failed',queue_sequence=1,input_json={'execution_policy':policy}));await db.flush()
 ledger=Ledger(rid,policy)
 async def concurrency():
  async def one(i):
   try:return await Ledger(rid,policy).reserve('parallel:'+str(i),estimated_tokens=60)
   except BudgetExceeded:return None
  keys=await asyncio.gather(*[one(i) for i in range(6)])
  assert len([k for k in keys if k])==3,keys
  return {'admitted':3,'rejected':3}
 await check('concurrent_root_locked_reservations',concurrency)
 async def settlement():
  async with session_scope() as db: keys=list(await db.scalars(select(RunBudgetCall.id).where(RunBudgetCall.root_run_id==rid)))
  await asyncio.gather(*[Ledger(rid,policy).settle(k,{'total_tokens':10,'input_tokens':8,'output_tokens':2}) for k in keys])
  await ledger.settle(keys[0],{'total_tokens':10,'input_tokens':8,'output_tokens':2})
  async with session_scope() as db:
   root=await db.get(Run,rid);summary=root.state_json['root_budget_state']
   assert summary['tokens']==30 and summary['iterations']==3 and summary['cost'] is None,summary
  return summary
 await check('idempotent_parallel_settlement_unknown_cost',settlement)
 async def restart():
  try: await Ledger(rid,policy).reserve('parallel:0',estimated_tokens=60)
  except ReliabilityError: return 'settled model identity cannot execute again'
  raise AssertionError('replay admitted')
 await check('fresh_ledger_identity_does_not_reset_usage',restart)
 async def increase():
  raised={**policy,'limits':{**policy['limits'],'max_iterations':4}}
  async with session_scope() as db:
   root=await db.get(Run,rid);root.input_json={'execution_policy':raised}
  key=await ledger.reserve('after-explicit-increase',estimated_tokens=20)
  await ledger.settle(key,None)
  async with session_scope() as db:
   root=await db.get(Run,rid);summary=root.state_json['root_budget_state']
  assert summary['tokens']==50 and summary['iterations']==4 and summary['unknown_usage_calls']==1,summary
  return summary
 await check('persisted_limit_increase_old_child_object_and_unknown_usage',increase)
 async with session_scope() as db:
  version=await db.scalar(text('select version()'));migration=await db.scalar(text('select version_num from alembic_version'))
 result={'status':'passed' if all(c['passed'] for c in checks) else 'failed','database_version':version,'migration':migration,'root_run_id':rid,'checks':checks,'scope':'real PG16 SQL transaction tests; does not establish application checkpoint continuation'}
 OUT.write_text(json.dumps(result,indent=2));print(json.dumps(result))
 await close_db()
asyncio.run(main())
