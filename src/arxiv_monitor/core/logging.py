"""结构化日志配置"""
from __future__ import annotations

import json
import sys
from functools import partial
from pathlib import Path

import structlog

# JSON 序列化器：保持中文原样输出（UTF-8 编码）
# 注意：如果日志采集器不支持 UTF-8，可能需要改回 ensure_ascii=True
_json_serializer = partial(json.dumps, ensure_ascii=False)


def setup_logging(verbose: bool = False, log_file: Path | None = None):
    """配置结构化日志"""

    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if sys.stderr.isatty():
        # 终端输出：彩色格式
        processors.append(structlog.dev.ConsoleRenderer())
    else:
        # 文件/管道：JSON 格式（中文不转义）
        processors.append(structlog.processors.JSONRenderer(serializer=_json_serializer))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            20 if not verbose else 10  # INFO or DEBUG
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None):
    """获取 logger"""
    return structlog.get_logger(name)
