"""进度上报工具类 (Phase 1)

ProgressReporter 在子进程内创建，不跨进程传递。
通过 LangGraph configurable 传递给各节点使用。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from arxiv_monitor.web.database import WebDatabase

logger = structlog.get_logger()


class TaskCancelledError(Exception):
    """任务被用户取消"""
    pass


class ProgressReporter:
    """
    进度上报工具类

    功能：
    - 更新 task_queue 表中的进度信息
    - 自动更新心跳时间
    - 检查取消信号，支持子进程主动退出
    - 支持原子自增计数器

    CLI 模式下仅记录日志，不写入数据库。
    """

    # 允许更新的计数器字段白名单（防止 SQL 注入）
    _ALLOWED_COUNTER_FIELDS = {
        "papers_fetched",
        "papers_analyzed",
        "papers_failed",
        "papers_selected",
    }

    def __init__(self, task_id: str | None, db: WebDatabase | None):
        """
        初始化进度上报器

        Args:
            task_id: 任务 ID，CLI 模式下为 None
            db: WebDatabase 实例，CLI 模式下为 None
        """
        self.task_id = task_id
        self.db = db
        self.cli_mode = task_id is None
        self._check_counter = 0  # 用于控制检查频率

    def report(
        self,
        stage: str,
        progress: int,
        stage_detail: str | None = None,
        check_cancelled: bool = True,
        **counters,
    ) -> None:
        """
        上报进度

        Args:
            stage: 当前阶段 key (如 "init", "fetching", "analyzing")
            progress: 进度百分比 0-100
            stage_detail: 阶段细节字符串 (如 "paper 8/15")，可为空
            check_cancelled: 是否检查取消信号
            **counters: 要更新的计数器 (papers_analyzed, papers_failed 等)

        Raises:
            TaskCancelledError: 检测到任务被取消时抛出
        """
        if self.cli_mode:
            detail = f" ({stage_detail})" if stage_detail else ""
            logger.info(f"[{progress}%] {stage}{detail}")
            return

        # 1. 更新状态到 DB
        self._update_db(stage, progress, stage_detail, **counters)

        # 2. 检查取消信号
        if check_cancelled:
            self._check_counter += 1
            if self._check_counter % 1 == 0:  # 每次都检查
                if self._is_cancelled():
                    logger.warning(
                        f"Task {self.task_id} detected cancellation signal. Exiting..."
                    )
                    raise TaskCancelledError("Task was cancelled by user")

    def _update_db(
        self,
        stage: str,
        progress: int,
        stage_detail: str | None = None,
        **counters,
    ) -> None:
        """更新数据库状态"""
        if not self.db or not self.task_id:
            return

        update_data = {
            "current_stage": stage,
            "progress": progress,
            "heartbeat_at": datetime.now(UTC).isoformat(),
        }

        if stage_detail is not None:
            update_data["stage_detail"] = stage_detail

        # 添加计数器更新
        for key, value in counters.items():
            if key in self._ALLOWED_COUNTER_FIELDS:
                update_data[key] = value

        self.db.update_task(self.task_id, **update_data)

    def heartbeat(self) -> None:
        """
        仅更新心跳时间 (低成本)

        用于长时间操作中保持心跳活跃。
        """
        if self.cli_mode:
            logger.debug("heartbeat")
            return

        if self.db and self.task_id:
            self.db.update_task(
                self.task_id,
                heartbeat_at=datetime.now(UTC).isoformat(),
            )

    def increment_analyzed(self) -> None:
        """
        原子自增 papers_analyzed 计数器

        用于并发 Worker 场景，避免读改写丢失更新。
        """
        if self.cli_mode:
            logger.debug("Analyzed +1")
            return

        if self.db and self.task_id:
            self.db.increment_task_counter(self.task_id, "papers_analyzed")

    def increment_failed(self) -> None:
        """
        原子自增 papers_failed 计数器

        用于并发 Worker 场景，避免读改写丢失更新。
        """
        if self.cli_mode:
            logger.debug("Failed +1")
            return

        if self.db and self.task_id:
            self.db.increment_task_counter(self.task_id, "papers_failed")

    def check_cancelled(self) -> bool:
        """
        检查任务是否被取消

        Returns:
            True 如果任务被取消，否则 False
        """
        return self._is_cancelled()

    def _is_cancelled(self) -> bool:
        """内部方法：检查取消状态"""
        if self.cli_mode:
            return False

        if not self.db or not self.task_id:
            return False

        status = self.db.get_task_status(self.task_id)
        return status == "cancelled"
