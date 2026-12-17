"""Persisted checkpoint and forgotten-memory comparison across an API restart."""
import asyncio,json,hashlib,sys
from pathlib import Path
from app.config import settings
from app.db import session_scope,close_db
from app.models.structured_memory import StructuredMemoryEntry
from app.agent.resources import agent_resources
async def main():
 assert settings.postgres_url.endswith('/followup_acceptance')
 source=json.loads(Path('/evaluation-output/live-foundation.json').read_text(encoding='utf-8'))
 fixture=source['restart_fixture'];tid=fixture['thread_id']
 await agent_resources.initialize()
 saved=await agent_resources.checkpointer.aget_tuple({'configurable':{'thread_id':tid,'checkpoint_ns':'','graph_version':'agent-state-v1'}})
 assert saved is not None
 digest=hashlib.sha256(json.dumps(saved.checkpoint,sort_keys=True,default=str).encode()).hexdigest()
 async with session_scope() as db:memory=await db.get(StructuredMemoryEntry,fixture['memory_id'])
 row={'checkpoint_sha256':digest,'memory_status':memory.status,'checkpoint_id':saved.config['configurable']['checkpoint_id'],'scope':'same persisted checkpoint and forgotten memory across dedicated API restart'}
 if sys.argv[1]=='after':
  before=json.loads(Path('/evaluation-output/restart-before.json').read_text())
  row['checkpoint_identical']=row['checkpoint_sha256']==before['checkpoint_sha256'];row['forget_survives_restart']=row['memory_status']=='forgotten'
 p=Path('/evaluation-output/restart-'+sys.argv[1]+'.json')
 with p.open('x',encoding='utf-8') as f:json.dump(row,f,indent=2)
 print(json.dumps(row))
 await agent_resources.close();await close_db()
asyncio.run(main())
