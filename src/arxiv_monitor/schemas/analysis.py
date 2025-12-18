"""论文分析结果 Schema"""
from pydantic import BaseModel, Field


class PaperAnalysis(BaseModel):
    """论文分析结果"""

    arxiv_id: str = Field(description="arXiv ID")
    title: str = Field(description="论文标题")

    one_line_highlight: str = Field(
        description="一句话概括论文最重要的亮点/贡献（中文，不超过50字）"
    )

    motivation: str = Field(
        description="研究动机：解决什么问题？为什么重要？（中文，2-3句话）"
    )
    method: str = Field(
        description="核心方法：提出什么方法/技术？（中文，3-5句话，要具体）"
    )
    experiments: str = Field(
        description="主要实验：在哪些数据集/任务验证？关键结果？（中文，2-3句话）"
    )
    conclusion: str = Field(
        description="结论与启示：主要结论？对领域意义？（中文，1-2句话）"
    )

    relevance_score: int = Field(
        ge=1, le=5,
        description="与用户主题相关度：1=不相关，5=高度相关"
    )
    tags: list[str] = Field(
        description="3-5个中文关键词标签"
    )
    limitations: str | None = Field(
        default=None,
        description="论文局限性或潜在问题（如有）"
    )
