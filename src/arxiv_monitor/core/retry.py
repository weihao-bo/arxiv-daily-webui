"""重试策略封装"""
from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import structlog
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

if TYPE_CHECKING:
    from arxiv_monitor.core.config import RetryConfig

logger = structlog.get_logger()


def is_retryable_error(exc: BaseException) -> bool:
    """
    判断是否为可重试错误

    不可重试（立即失败）：
    - 4xx 客户端错误（401/403/429 等认证/限流问题）

    可重试（所有其他错误）：
    - 网络超时 (TimeoutException)
    - 网络错误 (NetworkError)
    - 5xx 服务器错误
    - 解析错误、JSON 错误等
    """
    status_code = None

    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
    else:
        # 兼容非 httpx 异常（例如上游 SDK 抛出的 401/403/429 等）
        status_code = getattr(exc, "status_code", None)
        if status_code is None:
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)

    # 4xx 客户端错误不重试
    if status_code is not None:
        try:
            status_code_int = int(status_code)
        except (TypeError, ValueError):
            status_code_int = None
        if status_code_int is not None and 400 <= status_code_int < 500:
            return False
    # 其他所有错误都重试
    return True


def create_retry_decorator(config: RetryConfig):
    """
    创建重试装饰器

    使用 retry_if_exception 而非 retry_if_exception_type，
    以便精确控制 HTTP 状态码
    """
    return retry(
        stop=stop_after_attempt(config.max_attempts),
        wait=wait_exponential(
            multiplier=config.min_wait,
            max=config.max_wait,
            exp_base=config.exponential_base,
        ),
        retry=retry_if_exception(is_retryable_error),  # 使用自定义判断函数
        before_sleep=before_sleep_log(logger, log_level=20),  # INFO
        reraise=True,
    )
