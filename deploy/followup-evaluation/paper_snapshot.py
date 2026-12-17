import asyncio,json
from pathlib import Path
from sqlalchemy import select
from app.db import session_scope,close_db
from app.models.orm import Paper
from app.config import settings
async def main():
 assert settings.postgres_url.endswith('/followup_acceptance')
 async with session_scope() as db:rows=list(await db.scalars(select(Paper)))
 data={'database':'followup_acceptance','embedding_model':settings.embedding_model,'configured_embedding_batch_size':settings.embedding_batch_size,'papers':[{'paper_id':p.paper_id,'title':p.title,'status':p.status,'error':p.error} for p in rows]}
 with Path('/evaluation-output/paper-database-final.json').open('x',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,indent=2)
 print(json.dumps({'paper_count':len(rows)}));await close_db()
asyncio.run(main())
