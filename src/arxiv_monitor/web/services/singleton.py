"""单例服务管理"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog

from arxiv_monitor.web.database import WebDatabase
from arxiv_monitor.web.services.executor import Executor, is_process_alive, kill_process
from arxiv_monitor.web.services.queue_service import QueueService
from arxiv_monitor.web.services.scheduler import Scheduler
from arxiv_monitor.web.services.watchdog import Watchdog

logger = structlog.get_logger()

# 全局服务实例（非 Streamlit 环境下使用）
_services: dict[str, Any] | None = None


def recover_state(db: WebDatabase) -> None:
    """
    恢复服务状态

    策略：所有残留的 running 任务统一标记为 failed
    - 即使进程还存活，也标记失败（简单可靠）
    - 存活的子进程会因为父进程重启而成为孤儿进程，最终退出
    - 避免队列被永久阻塞
    """
    running_tasks = db.get_running_tasks()

    for task in running_tasks:
        pid = task.get("pid")

        # 如果进程还在，尝试终止它
        if pid and is_process_alive(pid):
            logger.info(f"终止残留进程: pid={pid}, task_id={task['id']}")
            kill_process(pid, timeout=5.0)

        # 统一标记为失败
        db.update_task(
            task["id"],
            status="failed",
            error_message="服务重启，任务被终止",
            completed_at=datetime.now(UTC).isoformat(),
        )

        # 清理不完整数据
        db.cleanup_incomplete_data(task["id"])

        logger.info(f"已清理残留任务: {task['id']}")


def get_services(db_path: str = "./data/monitor.db") -> dict[str, Any]:
    """
    获取服务实例

    这是非 Streamlit 环境下的服务获取方法。
    在 Streamlit 环境下，应使用 get_services_cached() 以确保进程级单例。
    """
    global _services

    if _services is not None:
        return _services

    # 初始化数据库
    db = WebDatabase(db_path)

    # 恢复状态
    recover_state(db)

    # 创建服务
    queue_service = QueueService(db)
    executor = Executor(queue_service)
    scheduler = Scheduler(queue_service)
    watchdog = Watchdog(queue_service, executor)

    # 启动服务
    executor.start()
    scheduler.start()
    watchdog.start()

    _services = {
        "db": db,
        "queue": queue_service,
        "executor": executor,
        "scheduler": scheduler,
        "watchdog": watchdog,
    }

    logger.info("服务已初始化")

    return _services


def stop_services() -> None:
    """停止所有服务"""
    global _services

    if _services is None:
        return

    if "watchdog" in _services:
        _services["watchdog"].stop()
    if "scheduler" in _services:
        _services["scheduler"].stop()
    if "executor" in _services:
        _services["executor"].stop()

    _services = None
    logger.info("服务已停止")


# Streamlit 专用的缓存版本
def get_services_cached():
    """
    Streamlit 环境下的服务获取方法

    使用 @st.cache_resource 确保进程级单例
    """
    try:
        import streamlit as st

        @st.cache_resource
        def _get_cached_services():
            return get_services()

        return _get_cached_services()
    except ImportError:
        # 非 Streamlit 环境
        return get_services()
