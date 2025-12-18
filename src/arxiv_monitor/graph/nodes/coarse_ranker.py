"""粗排节点 - 基于标题快速筛选论文"""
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
from arxiv_monitor.core.structured_output import invoke_with_structured_output
from arxiv_monitor.prompts.coarse_ranking import COARSE_RANKING_PROMPT
from arxiv_monitor.schemas.coarse_ranking import CoarseRankResult

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter
    from arxiv_monitor.schemas.paper import Paper

logger = structlog.get_logger()

# 默认每批处理的论文数
DEFAULT_BATCH_SIZE = 10


async def coarse_rank_papers(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    粗排：仅基于标题，批量快速筛选论文

    特性：
    - 仅使用标题和分类（不含摘要），低成本
    - 使用 1-5 分评分（与深度分析一致）
    - 先按阈值过滤，再按分数排序取 TopK
    - 部分失败时降级：该批论文全部保留
    - 漏项默认策略：LLM 未返回的论文赋予 threshold 分

    方案 A 重构：粗排是必须流程，移除 enabled 检查
    """
    configurable = config.get("configurable", {})
    model_manager = configurable["model_manager"]
    cfg = configurable["cfg"]
    reporter: ProgressReporter | None = configurable.get("reporter")

    # 上报进度（粗排阶段）
    if reporter:
        reporter.report(stage="coarse_ranking", progress=25)

    papers: list[Paper] = state.get("new_papers", [])
    topic_intent = state.get("topic_intent")

    # 空值检查
    if not papers:
        logger.info("没有论文需要粗排")
        return {"selected_papers": [], "new_papers": []}

    if not topic_intent:
        # 意图提取失败时，任务应该已经终止，这里是防御性检查
        raise RuntimeError(
            "缺少研究意图，无法进行粗排。"
            "请检查：1) 意图提取阶段是否成功；2) LLM API 是否正常响应"
        )

    # 获取意图描述
    intent_description = topic_intent.intent_description

    # 获取粗排配置（粗排是必须流程，不再检查 enabled）
    coarse_cfg = getattr(cfg, "coarse_rank", None)

    threshold = getattr(coarse_cfg, "threshold", 2) if coarse_cfg else 2
    top_k = getattr(coarse_cfg, "top_k", 40) if coarse_cfg else 40
    batch_size = (
        getattr(coarse_cfg, "batch_size", DEFAULT_BATCH_SIZE)
        if coarse_cfg else DEFAULT_BATCH_SIZE
    )
    # 修复 model=None 问题：使用 or 逻辑
    model_spec = (
        (coarse_cfg.model if coarse_cfg and coarse_cfg.model else None)
        or cfg.llm.keyword_model
    )

    # 生成意图预览（截断过长内容）
    intent_preview = (
        intent_description[:50] + "..."
        if len(intent_description) > 50
        else intent_description
    )
    logger.info(
        "开始粗排筛选",
        total_papers=len(papers),
        batch_size=batch_size,
        threshold=threshold,
        top_k=top_k,
        intent_preview=intent_preview,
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
            return await _coarse_rank_batch(
                batch=batch,
                batch_idx=batch_idx,
                intent_description=intent_description,
                model_manager=model_manager,
                model_spec=model_spec,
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
    scored_papers: list[tuple[Paper, int]] = []  # (paper, score)
    fallback_count = 0

    for i, result in enumerate(results):
        batch_paper_ids = {p.arxiv_id for p in batches[i]}

        if isinstance(result, Exception):
            # 该批失败，降级：全部保留（赋予阈值分数以确保通过）
            logger.error(f"批次 {i} 粗排失败: {result}，降级保留全部")
            for paper in batches[i]:
                scored_papers.append((paper, threshold))
            fallback_count += len(batches[i])
        elif result is None or not hasattr(result, "papers") or result.papers is None:
            # LLM 返回空值，降级：全部保留
            logger.warning(f"批次 {i} 粗排返回空值，降级保留全部")
            for paper in batches[i]:
                scored_papers.append((paper, threshold))
            fallback_count += len(batches[i])
        else:
            # 正常处理
            returned_ids = set()
            for item in result.papers:
                paper = paper_map.get(item.arxiv_id)
                if paper is None:
                    logger.warning(f"LLM 返回未知 arxiv_id: {item.arxiv_id}，跳过")
                    continue
                returned_ids.add(item.arxiv_id)
                scored_papers.append((paper, item.score))
                logger.debug(
                    f"粗排评分: {item.arxiv_id}, score={item.score}"
                )

            # 漏项默认策略：给未返回的论文赋予 threshold 分以保留
            missing_ids = batch_paper_ids - returned_ids
            for missing_id in missing_ids:
                paper = paper_map.get(missing_id)
                if paper:
                    logger.warning(f"LLM 未返回 {missing_id}，默认保留（score={threshold}）")
                    scored_papers.append((paper, threshold))

        # 上报进度
        if reporter:
            batch_progress = 25 + int(15 * (i + 1) / len(batches))
            reporter.report(
                stage="coarse_ranking",
                progress=batch_progress,
                stage_detail=f"batch {i + 1}/{len(batches)}",
            )

    # 漏斗模式：先按阈值过滤，再按分数排序取 TopK
    filtered = [(p, s) for p, s in scored_papers if s >= threshold]
    sorted_papers = sorted(filtered, key=lambda x: x[1], reverse=True)
    selected = [p for p, s in sorted_papers[:top_k]]

    logger.info(
        "粗排完成",
        total=len(papers),
        above_threshold=len(filtered),
        selected=len(selected),
        fallback=fallback_count,
    )

    # 上报进度（不再上报 papers_selected，由 dispatch 截断后上报）
    if reporter:
        reporter.report(
            stage="coarse_ranking",
            progress=40,
        )

    return {
        "selected_papers": selected,
        "new_papers": papers,
        "coarse_rank_threshold": threshold,
        "coarse_rank_count": len(selected),
    }


async def _coarse_rank_batch(
    batch: list,
    batch_idx: int,
    intent_description: str,
    model_manager,
    model_spec: str,
    retry_config,
    timeout: int,
) -> CoarseRankResult | None:
    """带重试的单批粗排，返回 None 表示失败"""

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
        # 构建论文文本（仅标题和分类，不含摘要）
        papers_text = "\n".join(
            f"[{i+1}] arxiv_id: {p.arxiv_id} | 分类: {p.primary_category} | 标题: {p.title}"
            for i, p in enumerate(batch)
        )

        prompt = COARSE_RANKING_PROMPT.format(
            intent_description=intent_description,
            paper_count=len(batch),
            papers_text=papers_text,
        )

        model = model_manager.get_model(
            model_spec,
            temperature=0.3,
            timeout=timeout,
        )

        logger.debug(f"粗排批次 {batch_idx}，论文数: {len(batch)}")

        # 使用结构化输出 + fallback 机制
        return await invoke_with_structured_output(
            model=model,
            prompt=prompt,
            schema=CoarseRankResult,
            fallback_to_json_parsing=True,
        )

    try:
        result = await _invoke()
        # 检查结果有效性
        if result is None:
            logger.error(
                "粗排批次 LLM 返回 None",
                batch_idx=batch_idx,
                model=model_spec,
            )
            return None
        if not hasattr(result, "papers") or result.papers is None:
            logger.error(
                "粗排批次 LLM 返回结构无效",
                batch_idx=batch_idx,
                model=model_spec,
                result_type=type(result).__name__,
                result_repr=repr(result)[:200],
            )
            return None
        return result
    except Exception as e:
        # 捕获所有异常并记录详细信息
        logger.error(
            "粗排批次调用失败",
            batch_idx=batch_idx,
            model=model_spec,
            error_type=type(e).__name__,
            error_msg=str(e),
            paper_count=len(batch),
        )
        raise
