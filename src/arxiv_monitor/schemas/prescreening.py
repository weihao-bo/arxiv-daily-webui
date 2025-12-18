"""预筛选结构化输出 Schema"""
from pydantic import BaseModel, Field


class PaperRelevanceItem(BaseModel):
    """单篇论文的相关度评估"""

    arxiv_id: str = Field(description="论文 arXiv ID")
    score: int = Field(ge=1, le=5, description="相关度评分 1-5")
    reason: str = Field(description="简短评分理由（一句话）")


class BatchPrescreeningResult(BaseModel):
    """批量预筛选结果"""

    papers: list[PaperRelevanceItem] = Field(
        description="每篇论文的相关度评估列表"
    )
