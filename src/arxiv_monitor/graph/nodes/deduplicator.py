"""Paper deduplication node"""
from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from arxiv_monitor.core.database import Database
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()


async def deduplicate_papers(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    论文预处理节点

    去重策略：
    - 定时任务 (trigger_type="scheduled"): 去重，过滤已分析过的论文
    - 立即执行 (trigger_type="manual"): 不去重，查询时间范围内的所有相关论文

    去重依据：同一个 job_id 下已分析过的 arxiv_id
    """
    configurable = config.get("configurable", {})
    reporter: ProgressReporter | None = configurable.get("reporter")
    db: Database | None = configurable.get("db")
    job_id: str | None = configurable.get("job_id")

    # 上报进度
    if reporter:
        reporter.report(stage="deduplicating", progress=22)

    all_papers = state["all_papers"]
    trigger_type = state.get("trigger_type", "manual")

    if not all_papers:
        logger.info("没有获取到论文")
        return {"new_papers": []}

    # 立即执行：不去重，直接返回所有论文
    if trigger_type != "scheduled":
        logger.info(
            "立即执行模式，跳过去重",
            total=len(all_papers),
            trigger_type=trigger_type,
        )
        if reporter:
            reporter.report(
                stage="deduplicating",
                progress=25,
                papers_new=len(all_papers),
            )
        return {"new_papers": all_papers}

    # 定时任务：去重，过滤已分析过的论文
    if not db or not job_id:
        logger.warning("缺少数据库或 job_id，跳过去重")
        if reporter:
            reporter.report(
                stage="deduplicating",
                progress=25,
                papers_new=len(all_papers),
            )
        return {"new_papers": all_papers}

    # 查询该 job 已分析过的论文
    try:
        analyzed_ids = db.get_analyzed_paper_ids_by_job(job_id)
        logger.info(f"该任务已分析过 {len(analyzed_ids)} 篇论文")
    except Exception as e:
        logger.warning(f"查询已分析论文失败: {e}，跳过去重")
        if reporter:
            reporter.report(
                stage="deduplicating",
                progress=25,
                papers_new=len(all_papers),
            )
        return {"new_papers": all_papers}

    # 过滤已分析的论文
    new_papers = [p for p in all_papers if p.arxiv_id not in analyzed_ids]
    deduped_count = len(all_papers) - len(new_papers)

    logger.info(
        "定时任务去重完成",
        total=len(all_papers),
        deduped=deduped_count,
        new=len(new_papers),
    )

    # 上报论文数
    if reporter:
        reporter.report(
            stage="deduplicating",
            progress=25,
            papers_new=len(new_papers),
        )

    return {"new_papers": new_papers}
