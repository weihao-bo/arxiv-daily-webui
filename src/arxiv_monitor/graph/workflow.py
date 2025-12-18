"""LangGraph workflow"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from arxiv_monitor.graph.nodes import (
    abstract_rank_papers,
    aggregate_analyses,
    analyze_single_paper,
    coarse_rank_papers,
    deduplicate_papers,
    extract_intent,
    fetch_papers,
    generate_report,
    send_emails,
    send_lark_notification,
)
from arxiv_monitor.graph.state import WorkflowState

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()

# 全局信号量，用于控制并发分析数
_analysis_semaphore: asyncio.Semaphore | None = None


def get_analysis_semaphore(max_concurrent: int) -> asyncio.Semaphore:
    """获取或创建分析信号量"""
    global _analysis_semaphore
    if _analysis_semaphore is None:
        _analysis_semaphore = asyncio.Semaphore(max_concurrent)
    return _analysis_semaphore


def dispatch_paper_analysis(
    state: WorkflowState,
    config: RunnableConfig,
) -> list[Send] | str:
    """
    将论文分发给独立的 Worker 进行 PDF 深度分析

    使用 LangGraph Send API 实现 map-reduce 模式：
    - 每篇论文创建一个 Send，发送到 "analyze_paper" 节点
    - 所有 Worker 完成后，结果通过 Annotated[list, operator.add] 自动聚合

    三阶段漏斗流程：
    - 阶段1（粗排）已完成：selected_papers
    - 阶段2（摘要分析）已完成：pdf_papers
    - 阶段3（本阶段）：PDF 深度分析，不再筛选

    路由逻辑：
    - 有论文：分发到 analyze_paper
    - 无论文：跳到 report（生成"无论文"报告）
    """
    configurable = config.get("configurable", {})
    cfg = configurable.get("cfg")
    reporter: ProgressReporter | None = configurable.get("reporter")

    # 使用 pdf_papers（摘要分析结果），回退到 selected_papers 或 new_papers
    papers = state.get("pdf_papers") or state.get("selected_papers") or state.get("new_papers", [])

    if not papers:
        # 无论文：跳到 report 节点（生成"无论文"报告）
        logger.info("没有需要分析的论文，跳转到报告生成")
        return "skip_to_report"

    # 阶段3: PDF 深度分析不再做截断，截断已在摘要分析阶段完成

    # 上报进度
    if reporter:
        reporter.report(
            stage="pdf_analysis",
            progress=70,
        )

    analysis_mode = cfg.analysis.mode if cfg else "abstract_only"

    # 获取意图描述（此处不应为空，因为前序节点已校验）
    topic_intent = state.get("topic_intent")
    if not topic_intent or not topic_intent.intent_description:
        # 异常状态：前序节点应已确保 topic_intent 存在
        logger.warning("意图描述为空，这是异常状态（前序节点应已校验）")
        # 使用原始 topic 作为降级方案，而非静默传空
        intent_description = state.get("topic", "")
    else:
        intent_description = topic_intent.intent_description

    logger.info(f"分发 PDF 深度分析，论文数: {len(papers)}")

    return [
        Send(
            "analyze_paper",
            {
                "paper": paper,  # Paper 对象，非 arxiv_id
                "topic": state["topic"],  # 保留原始 topic
                "intent_description": intent_description,  # 新增：传递意图描述
                "analysis_mode": analysis_mode,
                "analyses": [],
                "failed_analyses": [],
            }
        )
        for paper in papers
    ]


def create_workflow(checkpoint_path: str | None = None) -> StateGraph:
    """
    创建 LangGraph 工作流

    三阶段漏斗流程：
    START → extract_intent → fetch → deduplicate → coarse_rank → abstract_rank
          ↓
          dispatch (条件边，使用 Send API)
          ↓
    ┌─────┴─────┬─────┬─────┬───────┐
    │ analyze   │ ... │ ... │ (无)  │
    │ paper_1   │     │     │ → END │
    └─────┬─────┴─────┴─────┘
          ↓ (自动聚合)
    aggregate → report → email → lark → END

    阶段说明：
    - 阶段1 (coarse_rank): 粗排，仅标题，threshold + top_k 过滤
    - 阶段2 (abstract_rank): 摘要分析，标题+摘要，threshold + top_k 过滤
    - 阶段3 (analyze_paper): PDF 深度分析，不过滤，更新最终评分
    - 报告：所有论文按评分排序推送，不再按 min_relevance 过滤
    """

    builder = StateGraph(WorkflowState)

    # ===== 添加节点 =====
    builder.add_node("extract_intent", extract_intent)
    builder.add_node("fetch_papers", fetch_papers)
    builder.add_node("deduplicate", deduplicate_papers)

    # 阶段1: 粗排（仅标题）
    builder.add_node("coarse_rank", coarse_rank_papers)

    # 阶段2: 摘要分析（标题+摘要）
    builder.add_node("abstract_rank", abstract_rank_papers)

    # 阶段3: PDF 深度分析 (Worker)
    builder.add_node("analyze_paper", analyze_single_paper)

    # 聚合节点
    builder.add_node("aggregate", aggregate_analyses)

    builder.add_node("report", generate_report)
    builder.add_node("email", send_emails)
    builder.add_node("lark", send_lark_notification)

    # ===== 定义边 =====
    builder.add_edge(START, "extract_intent")
    builder.add_edge("extract_intent", "fetch_papers")
    builder.add_edge("fetch_papers", "deduplicate")
    builder.add_edge("deduplicate", "coarse_rank")

    # 阶段1 → 阶段2
    builder.add_edge("coarse_rank", "abstract_rank")

    # 条件边：从阶段2出发，使用 Send API 分发 PDF 深度分析任务
    # 路由逻辑：
    # - "analyze_paper": 有论文（pdf_papers），分发 PDF 分析任务
    # - "skip_to_report": 无论文，跳到报告生成（生成"无论文"报告）
    builder.add_conditional_edges(
        "abstract_rank",  # 从阶段2出发
        dispatch_paper_analysis,
        {
            "skip_to_report": "report",  # 无论文时，跳到 report 生成"无论文"报告
            "analyze_paper": "analyze_paper",  # 有论文时分发 PDF 分析
        },
    )

    # Worker 完成后汇聚到 aggregate
    builder.add_edge("analyze_paper", "aggregate")

    # aggregate 后生成报告
    builder.add_edge("aggregate", "report")

    # report 后发送邮件
    builder.add_edge("report", "email")

    builder.add_edge("email", "lark")
    builder.add_edge("lark", END)

    # ===== 编译 (带 Checkpointer) =====
    checkpointer = None
    if checkpoint_path:
        checkpointer = AsyncSqliteSaver.from_conn_string(checkpoint_path)

    return builder.compile(checkpointer=checkpointer)
