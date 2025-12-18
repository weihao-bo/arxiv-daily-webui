"""粗排结构化输出 Schema"""
from pydantic import BaseModel, Field


class CoarseRankItem(BaseModel):
    """单篇论文的粗排评估"""

    arxiv_id: str = Field(description="论文 arXiv ID")
    score: int = Field(ge=1, le=5, description="相关度评分 1-5")
    # reason 设为可选，prompt 不强制要求，但 LLM 可以选择输出
    reason: str | None = Field(default=None, description="简短评分理由（可选）")


class CoarseRankResult(BaseModel):
    """批量粗排结果"""

    papers: list[CoarseRankItem] = Field(
        description="每篇论文的相关度评估列表"
    )
