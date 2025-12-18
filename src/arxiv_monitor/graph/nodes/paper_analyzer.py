"""Paper analysis node"""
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

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()

# Module-level semaphore for concurrency control
_semaphore: asyncio.Semaphore | None = None


def _get_semaphore(max_concurrent: int) -> asyncio.Semaphore:
    """Get or create semaphore (lazy init)"""
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(max_concurrent)
    return _semaphore


async def analyze_single_paper(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    分析单篇论文 (Worker 节点)

    特性：
    - 使用 asyncio.Semaphore 控制并发数，避免触发 API 速率限制
    - 使用 tenacity 进行单项重试（仅 5xx/网络错误）
    - 失败后记录到 failed_analyses，不抛出异常
    - 支持 abstract_only 和 with_pdf 两种模式
    """
    configurable = config.get("configurable", {})
    model_manager = configurable["model_manager"]
    cfg = configurable["cfg"]
    db = configurable["db"]
    reporter: ProgressReporter | None = configurable.get("reporter")

    paper = state["paper"]
    topic = state["topic"]
    intent_description = state.get("intent_description", "")
    analysis_mode = state["analysis_mode"]
    model_spec = cfg.llm.analysis_model

    # 获取信号量，控制并发
    semaphore = _get_semaphore(cfg.llm.max_concurrent)

    async with semaphore:
        logger.info(
            "开始分析论文",
            arxiv_id=paper.arxiv_id,
            title=paper.title[:50],
            mode=analysis_mode,
        )

        stage = "init"
        content_source = "unknown"
        content_chars = 0

        try:
            # 获取论文内容
            stage = "fetch_content"
            if analysis_mode == "with_pdf":
                pdf_extractor = configurable.get("pdf_extractor")
                if pdf_extractor:
                    content_source = "pdf"
                    content = await pdf_extractor.get_paper_text(paper)
                else:
                    content_source = "abstract_fallback_no_pdf_extractor"
                    content = paper.abstract
            else:
                content_source = "abstract"
                content = paper.abstract

            content_chars = len(content) if content else 0
            logger.debug(
                "论文内容准备完成",
                arxiv_id=paper.arxiv_id,
                content_source=content_source,
                content_chars=content_chars,
            )

            # 带重试的 LLM 调用
            stage = "llm_invoke"
            analysis = await _analyze_with_retry(
                model_manager=model_manager,
                model_spec=model_spec,
                paper=paper,
                content=content,
                intent_description=intent_description,
                retry_config=cfg.retry,
                timeout=cfg.llm.request_timeout,
            )

            # 保存到数据库
            stage = "db_save"
            db.save_paper(paper)
            db.save_analysis(
                analysis,
                topic=topic,
                analysis_mode=analysis_mode,
                model_used=model_spec,
                job_id=configurable.get("job_id"),
                task_id=configurable.get("task_id"),
            )

            # 记录完成，包含意图信息便于回溯
            logger.info(
                "论文分析完成",
                arxiv_id=paper.arxiv_id,
                relevance_score=getattr(analysis, "relevance_score", None),
                model=model_spec,
                intent_hash=hash(intent_description) if intent_description else None,
            )

            # Phase 1: 原子自增 papers_analyzed
            if reporter:
                reporter.increment_analyzed()

            return {
                "analyses": [analysis],
                "failed_analyses": [],
            }

        except Exception as e:
            logger.exception(
                "论文分析失败",
                arxiv_id=paper.arxiv_id,
                stage=stage,
                mode=analysis_mode,
                model=model_spec,
                content_source=content_source,
                content_chars=content_chars,
                error_type=type(e).__name__,
                error_msg=str(e),
            )

            # 记录失败，但不抛出异常（不影响其他论文）
            db.record_failed_paper(
                run_id=configurable.get("run_id", "unknown"),
                arxiv_id=paper.arxiv_id,
                error_message=f"{stage} | {type(e).__name__}: {e}",
            )

            # Phase 1: 原子自增 papers_failed
            if reporter:
                reporter.increment_failed()

            return {
                "analyses": [],
                "failed_analyses": [{
                    "arxiv_id": paper.arxiv_id,
                    "title": paper.title,
                    "error": str(e),
                }],
            }


async def _analyze_with_retry(
    model_manager,
    model_spec: str,
    paper,
    content: str,
    intent_description: str,
    retry_config,
    timeout: int,
):
    """
    带重试的 LLM 分析

    重试策略：
    - 仅对 5xx 服务器错误和网络错误重试
    - 4xx 客户端错误（如 401/403/429）不重试，直接失败
    """
    from arxiv_monitor.prompts.paper_analysis import PAPER_ANALYSIS_PROMPT
    from arxiv_monitor.schemas.analysis import PaperAnalysis

    @retry(
        stop=stop_after_attempt(retry_config.max_attempts),
        wait=wait_exponential(
            multiplier=retry_config.min_wait,
            max=retry_config.max_wait,
            exp_base=retry_config.exponential_base,
        ),
        retry=retry_if_exception(is_retryable_error),  # 使用自定义判断
        reraise=True,
    )
    async def _invoke():
        model = model_manager.get_structured_model(
            model_spec,
            PaperAnalysis,
            temperature=0.3,
            timeout=timeout,  # 透传超时配置
        )

        prompt = PAPER_ANALYSIS_PROMPT.format(
            intent_description=intent_description,
            title=paper.title,
            arxiv_id=paper.arxiv_id,
            content=content,
        )

        result = await model.ainvoke(prompt)
        if result is None:
            raise ValueError("LLM 返回 None")
        return result

    return await _invoke()
