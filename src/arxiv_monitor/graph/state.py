"""LangGraph State 定义"""
from __future__ import annotations

import operator
from datetime import datetime
from typing import Annotated

from typing_extensions import TypedDict

from arxiv_monitor.schemas.analysis import PaperAnalysis
from arxiv_monitor.schemas.paper import Paper
from arxiv_monitor.schemas.topic_intent import TopicIntent


class WorkflowState(TypedDict):
    """主工作流状态"""

    # ===== 输入 =====
    topic: str  # 用户原始输入（保留，用于可追溯性）
    time_range: str
    run_id: str
    analysis_mode: str
    reanalysis: bool
    trigger_type: str  # "manual" | "scheduled" - 用于决定是否去重

    # ===== 中间状态 =====
    topic_intent: TopicIntent | None  # 替代原来的 keywords
    all_papers: list[Paper]
    new_papers: list[Paper]

    # 阶段1: 粗排后入选摘要分析的论文列表
    selected_papers: list[Paper]

    # 阶段2: 摘要分析后入选 PDF 深度分析的论文列表
    pdf_papers: list[Paper]

    # 周末调整说明（如果有）
    date_adjustment_note: str | None

    # ===== 筛选统计 =====
    coarse_rank_threshold: int  # 粗排阈值
    coarse_rank_count: int  # 粗排后论文数
    abstract_rank_threshold: int  # 摘要分析阈值
    abstract_rank_count: int  # 摘要分析后论文数

    # 使用 Annotated + operator.add 实现并行写入的聚合
    analyses: Annotated[list[PaperAnalysis], operator.add]
    failed_analyses: Annotated[list[dict], operator.add]  # {arxiv_id, error}

    # ===== 输出 =====
    report_md_path: str | None
    report_html_path: str | None
    emails_sent: list[str]
    lark_sent: bool
    lark_error: str | None

    # ===== 元信息 =====
    started_at: datetime
    completed_at: datetime | None
    errors: list[str]


class PaperAnalysisState(TypedDict):
    """单篇论文分析的 Worker 状态 (Send API 使用)"""
    paper: Paper
    topic: str  # 保留原始 topic，用于数据库存储
    intent_description: str  # 新增：传递意图描述，用于分析 prompt
    analysis_mode: str

    # Worker 输出 (会被聚合到主状态)
    analyses: Annotated[list[PaperAnalysis], operator.add]
    failed_analyses: Annotated[list[dict], operator.add]
