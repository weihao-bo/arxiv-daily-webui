"""看门狗：定期检查僵死任务"""
from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import structlog

from arxiv_monitor.web.services.executor import is_process_alive, kill_process

if TYPE_CHECKING:
    from arxiv_monitor.web.services.executor import Executor
    from arxiv_monitor.web.services.queue_service import QueueService

logger = structlog.get_logger()


class Watchdog:
    """
    看门狗：定期检查僵死的 running 任务

    场景：
    - 子进程启动失败（PID 为空）
    - 子进程被外部 kill
    - 子进程卡死超时（基于心跳检测）
    - Executor 线程崩溃

    Phase 1 变更：
    - 心跳超时阈值调整为 600s（覆盖最坏单次分析耗时）
    - 排除 cancelled 状态的任务
    - 基于 heartbeat_at 检测心跳超时
    """

    # Phase 1: 超时阈值调整为 600s
    # 最坏单次分析耗时 = request_timeout(120s) × max_attempts(3) + backoff + PDF 下载 ≈ 423s
    # 保守设置 600s 以覆盖最坏情况 + 安全边际
    HEARTBEAT_TIMEOUT_SECONDS = 600  # 心跳超时阈值
    CHECK_INTERVAL = 30  # 检查间隔（秒）
    NO_PID_TIMEOUT_SECONDS = 120  # 启动超时：PID 为空的超时阈值（秒）

    def __init__(self, queue: QueueService, executor: Executor):
        self.queue = queue
        self.executor = executor
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """启动看门狗线程"""
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        logger.info("Watchdog 已启动")

    def stop(self) -> None:
        """停止看门狗"""
        self._stop_event.set()
        logger.info("Watchdog 已停止")

    def _run_loop(self) -> None:
        """主循环：每 30 秒检查一次（带异常处理）"""
        while not self._stop_event.is_set():
            try:
                self._check_zombie_tasks()
            except Exception as e:
                # 捕获所有异常，防止线程崩溃
                logger.error(f"Watchdog 检查异常: {e}", exc_info=True)
            self._stop_event.wait(timeout=self.CHECK_INTERVAL)

    def _is_executor_alive(self) -> bool:
        """检查 Executor 线程是否存活"""
        thread = self.executor._thread
        return thread is not None and thread.is_alive()

    def _check_zombie_tasks(self) -> None:
        """
        检查并清理僵死任务

        Phase 1 判定规则（按优先级）：
        1. 启动超时：status=running AND heartbeat_at IS NULL AND (now - started_at) > 120s
        2. 心跳超时：heartbeat_at IS NOT NULL AND (now - heartbeat_at) > 600s
        3. 进程异常退出：status=running AND pid IS NOT NULL AND kill(pid, 0) 失败
        4. 已取消/完成：status IN ('cancelled', 'completed', 'failed') → 不处理
        """
        running_tasks = self.queue.get_running_tasks()
        executor_alive = self._is_executor_alive()

        for task in running_tasks:
            pid = task.get("pid")
            started_at = task.get("started_at")
            heartbeat_at = task.get("heartbeat_at")
            task_id = task["id"]
            status = task.get("status")

            # Phase 1: 排除 cancelled 状态（已取消的不处理）
            if status in ("cancelled", "completed", "failed"):
                continue

            # 判断是否是 Executor 当前管理的任务
            is_current_task = (
                self.executor.current_task
                and self.executor.current_task["id"] == task_id
            )

            is_zombie = False
            reason = ""

            # 优先级 1：启动超时（heartbeat_at 为空）
            if not heartbeat_at:
                if started_at:
                    start_time = datetime.fromisoformat(
                        started_at.replace("Z", "+00:00")
                    )
                    elapsed = datetime.now(UTC) - start_time

                    # 如果 Executor 线程死了，立即标记失败
                    if is_current_task and not executor_alive:
                        is_zombie = True
                        reason = "Executor 线程已崩溃，子进程未启动"
                    # 启动超时：超过阈值还没有心跳
                    elif elapsed > timedelta(seconds=self.NO_PID_TIMEOUT_SECONDS):
                        is_zombie = True
                        reason = f"子进程启动超时（>{self.NO_PID_TIMEOUT_SECONDS}秒无心跳）"
                else:
                    # 没有 started_at 但状态是 running，异常情况
                    is_zombie = True
                    reason = "任务状态异常（无启动时间）"

            # 优先级 2：心跳超时（heartbeat_at 存在但过期）
            elif heartbeat_at:
                heartbeat_time = datetime.fromisoformat(
                    heartbeat_at.replace("Z", "+00:00")
                )
                elapsed = datetime.now(UTC) - heartbeat_time
                if elapsed > timedelta(seconds=self.HEARTBEAT_TIMEOUT_SECONDS):
                    is_zombie = True
                    reason = f"心跳超时（>{self.HEARTBEAT_TIMEOUT_SECONDS}秒无响应）"
                    # 尝试终止进程
                    if pid:
                        kill_process(pid)

            # 优先级 3：进程已死（跳过 Executor 正在管理的任务）
            if not is_zombie and pid and not is_current_task and not is_process_alive(pid):
                is_zombie = True
                reason = "子进程异常退出"

            if is_zombie:
                # 如果是 current_task，需要清除 Executor 的状态
                if is_current_task:
                    self.executor.current_task = None
                    self.executor.current_process = None
                self._mark_failed(task, reason)

    def _mark_failed(self, task: dict, reason: str) -> None:
        """标记任务失败并清理"""
        self.queue.update_task(
            task["id"],
            status="failed",
            error_message=reason,
            completed_at=datetime.now(UTC).isoformat(),
        )

        # 清理不完整数据
        self.queue.cleanup_incomplete_data(task["id"])

        logger.warning(f"看门狗清理僵死任务: {task['id']}, 原因: {reason}")
