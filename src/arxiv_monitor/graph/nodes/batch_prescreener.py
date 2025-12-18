"""批量预筛选节点 - LLM 批量判断论文相关度"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog
from langchain_core.runnables import RunnableConfig
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from arxiv_monitor.core.retry import is_retryable_error
from arxiv_monitor.prompts.batch_prescreening import BATCH_PRESCREENING_PROMPT
from arxiv_monitor.schemas.prescreening import BatchPrescreeningResult

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter
    from arxiv_monitor.schemas.paper import Paper

logger = structlog.get_logger()

# 每批处理的论文数
BATCH_SIZE = 10


async def batch_prescreen_papers(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    批量预筛选：将论文分批，并行调用 LLM 判断相关度

    特性：
    - 使用 Pydantic 结构化输出，无需手动解析 JSON
    - 并行处理，Semaphore 控制并发
    - 部分失败时降级：该批论文全部保留
    """
    configurable = config.get("configurable", {})
    model_manager = configurable["model_manager"]
    cfg = configurable["cfg"]
    reporter: ProgressReporter | None = configurable.get("reporter")

    # Phase 1: 上报进度（预筛选阶段对应 coarse_ranking 的位置）
    if reporter:
        reporter.report(stage="coarse_ranking", progress=30)

    papers: list[Paper] = state.get("new_papers", [])
    topic_intent = state.get("topic_intent")

    # 空值检查
    if not papers:
        logger.info("没有论文需要预筛选")
        return {"new_papers": []}

    if not topic_intent:
        logger.warning("缺少研究意图，跳过预筛选，保留全部论文")
        return {"new_papers": papers}

    # 获取意图描述
    intent_description = topic_intent.intent_description

    # 使用 coarse_rank.threshold 作为阈值（min_relevance 已弃用）
    min_score = getattr(cfg.coarse_rank, "threshold", 3)
    batch_size = getattr(cfg.prescreening, "batch_size", None) or BATCH_SIZE

    logger.info(
        "开始批量预筛选",
        total_papers=len(papers),
        batch_size=batch_size,
        min_score=min_score,
    )

    # 分批
    batches = [
        papers[i : i + batch_size]
        for i in range(0, len(papers), batch_size)
    ]

    # 并行控制
    semaphore = asyncio.Semaphore(cfg.llm.max_concurrent)

    async def process_batch(batch: list[Paper], batch_idx: int):
        async with semaphore:
            return await _prescreen_batch(
                batch=batch,
                batch_idx=batch_idx,
                intent_description=intent_description,
                model_manager=model_manager,
                model_spec=cfg.llm.keyword_model,  # 用轻量模型
                retry_config=cfg.retry,
                timeout=cfg.llm.request_timeout,
            )

    # 并行执行，部分失败不阻断
    results = await asyncio.gather(
        *[process_batch(b, i) for i, b in enumerate(batches)],
        return_exceptions=True,
    )

    # 处理结果
    paper_map = {p.arxiv_id: p for p in papers}  # O(1) 查找
    scored_papers = []
    fallback_count = 0

    for i, result in enumerate(results):
        if isinstance(result, Exception):
            # 该批失败，降级：全部保留
            logger.error(f"批次 {i} 预筛选失败: {result}，降级保留全部")
            scored_papers.extend(batches[i])
            fallback_count += len(batches[i])
        elif result is None or not hasattr(result, "papers") or result.papers is None:
            # LLM 返回空值，降级：全部保留
            logger.warning(f"批次 {i} 预筛选返回空值，降级保留全部")
            scored_papers.extend(batches[i])
            fallback_count += len(batches[i])
        else:
            # 正常处理
            for item in result.papers:
                paper = paper_map.get(item.arxiv_id)
                if paper is None:
                    logger.warning(f"LLM 返回未知 arxiv_id: {item.arxiv_id}，跳过")
                    continue
                if item.score >= min_score:
                    scored_papers.append(paper)
                    logger.debug(
                        f"论文通过预筛选: {item.arxiv_id}, score={item.score}"
                    )
                else:
                    logger.debug(
                        f"论文被过滤: {item.arxiv_id}, score={item.score}"
                    )

    logger.info(
        "预筛选完成",
        total=len(papers),
        passed=len(scored_papers),
        filtered=len(papers) - len(scored_papers),
        fallback=fallback_count,
    )

    return {"new_papers": scored_papers}


async def _prescreen_batch(
    batch: list,
    batch_idx: int,
    intent_description: str,
    model_manager,
    model_spec: str,
    retry_config,
    timeout: int,
) -> BatchPrescreeningResult:
    """带重试的单批预筛选"""

    @retry(
        stop=stop_after_attempt(retry_config.max_attempts),
        wait=wait_exponential(
            multiplier=retry_config.min_wait,
            max=retry_config.max_wait,
            exp_base=retry_config.exponential_base,
        ),
        retry=retry_if_exception(is_retryable_error),
        reraise=True,
    )
    async def _invoke():
        # 构建论文文本
        papers_text = "\n\n".join(
            f"### [{i+1}] arxiv_id: {p.arxiv_id}\n"
            f"**标题**: {p.title}\n"
            f"**摘要**: {p.abstract[:500]}..."
            for i, p in enumerate(batch)
        )

        prompt = BATCH_PRESCREENING_PROMPT.format(
            intent_description=intent_description,
            paper_count=len(batch),
            papers_text=papers_text,
        )

        # 使用结构化输出
        model = model_manager.get_structured_model(
            model_spec,
            BatchPrescreeningResult,
            temperature=0.3,
            timeout=timeout,
        )

        logger.debug(f"预筛选批次 {batch_idx}，论文数: {len(batch)}")

        return await model.ainvoke(prompt)

    return await _invoke()
