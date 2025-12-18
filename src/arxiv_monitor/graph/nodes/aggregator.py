"""Analysis aggregator node"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()


async def aggregate_analyses(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    聚合分析结果

    这个节点在所有 paper_analyzer Worker 完成后执行
    由于使用了 Annotated[list, operator.add]，结果会自动聚合
    这里主要用于日志记录和状态整理
    """
    configurable = config.get("configurable", {})
    reporter: ProgressReporter | None = configurable.get("reporter")

    # Phase 1: 上报进度
    if reporter:
        reporter.report(stage="aggregating", progress=85)

    analyses = state.get("analyses", [])
    failed = state.get("failed_analyses", [])

    # 去重：同一 arxiv_id 只保留相关度更高的一条
    unique: dict[str, Any] = {}
    for analysis in analyses:
        existing = unique.get(analysis.arxiv_id)
        if not existing or analysis.relevance_score > existing.relevance_score:
            unique[analysis.arxiv_id] = analysis

    deduped = list(unique.values())

    logger.info(
        "分析聚合完成",
        success=len(deduped),
        failed=len(failed),
    )

    # 按相关度排序
    sorted_analyses = sorted(
        deduped,
        key=lambda x: x.relevance_score,
        reverse=True,
    )

    return {
        "analyses": sorted_analyses,
    }
