"""主题意图 Schema"""
from pydantic import BaseModel, Field


class TopicIntent(BaseModel):
    """从用户输入提取的研究意图"""

    intent_description: str = Field(
        description=(
            "用于匹配论文的意图描述（中文为主，保留关键英文术语，建议 2-4 句，不超过 500 字）。"
            "应清晰说明：用户想找什么类型的论文、关注哪些核心问题、"
            "希望解决什么需求。该描述将直接用于评估论文相关性。"
        )
    )
