"""图谱数据查询 API 路由。"""

from fastapi import APIRouter, HTTPException

from app.services.graph_store import graph_store

router = APIRouter(prefix="/api/graph", tags=["graph"])


@router.get("/subgraph/{paper_id}")
async def get_subgraph(paper_id: str) -> dict:
    """返回某论文的 1-hop 邻域子图 JSON。

    包含中心 Paper 节点的全部属性，以及所有出边的类型和目标节点信息。
    Method 目标节点附带跨论文引用次数 paper_count。
    """
    subgraph = await graph_store.get_paper_subgraph(paper_id)
    if subgraph["paper"] is None:
        raise HTTPException(status_code=404, detail=f"Paper not found: {paper_id}")
    return subgraph
