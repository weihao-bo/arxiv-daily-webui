"""Intent extraction node"""
from __future__ import annotations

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
from arxiv_monitor.prompts.intent_extraction import INTENT_EXTRACTION_PROMPT
from arxiv_monitor.schemas.topic_intent import TopicIntent

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()


async def extract_intent(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    从用户输入提取研究意图

    将用户输入（无论长短）转换为一段用于匹配论文的意图描述。
    对 retryable error（5xx/网络错误）做重试，其他错误直接失败。
    失败时抛出异常，不做 fallback（避免后续成本爆炸）。
    """
    configurable = config.get("configurable", {})
    model_manager = configurable["model_manager"]
    cfg = configurable["cfg"]
    reporter: ProgressReporter | None = configurable.get("reporter")

    topic = state["topic"]
    logger.info("开始提取研究意图", topic=topic)

    # 上报进度
    if reporter:
        reporter.report(stage="intent_extraction", progress=5)

    try:
        intent = await _extract_intent_with_retry(
            topic=topic,
            model_manager=model_manager,
            model_spec=cfg.llm.keyword_model,
            retry_config=cfg.retry,
            timeout=cfg.llm.request_timeout,
        )

        # 校验输出非空
        if not intent or not intent.intent_description or not intent.intent_description.strip():
            raise ValueError("意图提取结果为空")

        logger.info(
            "研究意图提取完成",
            intent_preview=intent.intent_description[:100] + "..."
            if len(intent.intent_description) > 100
            else intent.intent_description,
        )

        return {"topic_intent": intent}

    except Exception as e:
        logger.error("研究意图提取失败", error=str(e))
        # 提供更可操作的错误信息
        error_hint = _get_error_hint(e)
        raise RuntimeError(f"研究意图提取失败: {e}{error_hint}") from e


async def _extract_intent_with_retry(
    topic: str,
    model_manager,
    model_spec: str,
    retry_config,
    timeout: int,
) -> TopicIntent:
    """带重试的意图提取"""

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
        model = model_manager.get_structured_model(
            model_spec,
            TopicIntent,
            temperature=0.3,
            timeout=timeout,
        )
        prompt = INTENT_EXTRACTION_PROMPT.format(topic=topic)
        return await model.ainvoke(prompt)

    return await _invoke()


def _get_error_hint(error: Exception) -> str:
    """根据错误类型提供可操作的提示"""
    error_str = str(error).lower()

    if "timeout" in error_str:
        return "（建议：检查网络连接或增加 request_timeout）"
    elif "rate" in error_str or "429" in error_str:
        return "（建议：降低并发数或稍后重试）"
    elif "401" in error_str or "403" in error_str or "auth" in error_str:
        return "（建议：检查 API Key 是否正确配置）"
    elif "quota" in error_str or "insufficient" in error_str:
        return "（建议：检查 API 额度是否充足）"
    elif "connection" in error_str or "network" in error_str:
        return "（建议：检查网络连接）"

    return ""
