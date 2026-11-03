import asyncio,json
from pathlib import Path
from sqlalchemy import select
from app.db import session_scope,close_db
from app.models.orm import Run,User,RunBudgetCall
from app.api.runs import _run_dict
async def main():
 async with session_scope() as db:
  rows=list(await db.scalars(select(Run).join(User,User.id==Run.user_id).where(User.display_name=='Budget isolated acceptance')))
  records=[]
  for row in rows:
   calls=list(await db.scalars(select(RunBudgetCall).where(RunBudgetCall.root_run_id==row.id)))
   records.append({'run':_run_dict(row),'ledger':[{'id':c.id,'payload':c.payload} for c in calls]})
 p=Path('/evaluation-output/budget-http-recovered.json')
 with p.open('x',encoding='utf-8') as f:json.dump({'reason':'Initial ready report write failed on Windows GBK; recovered persisted SQL without replaying operations','records':records},f,ensure_ascii=False,indent=2,default=str)
 print(json.dumps({'recovered_runs':len(records)}))
 await close_db()
asyncio.run(main())
