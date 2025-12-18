"""串行任务执行器"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from arxiv_monitor.web.services.queue_service import QueueService

logger = structlog.get_logger()


class Executor:
    """串行任务执行器"""

    def __init__(self, queue: QueueService, logs_dir: str = "./logs"):
        self.queue = queue
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.current_process: subprocess.Popen | None = None
        self.current_task: dict | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """启动执行器后台线程"""
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        logger.info("Executor 已启动")

    def stop(self) -> None:
        """停止执行器"""
        self._stop_event.set()
        self._terminate_current("服务关闭")
        logger.info("Executor 已停止")

    def cancel_current(self) -> bool:
        """取消当前运行的任务"""
        return self._terminate_current("用户取消")

    def _terminate_current(self, reason: str) -> bool:
        """终止当前任务并清理"""
        if not self.current_process:
            return False

        task = self.current_task

        # 1. 发送 SIGTERM
        try:
            self.current_process.terminate()
        except (OSError, ProcessLookupError):
            pass

        try:
            self.current_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # 2. 强制 SIGKILL
            try:
                self.current_process.kill()
                self.current_process.wait()
            except (OSError, ProcessLookupError):
                pass

        if task:
            # 3. 更新状态
            self.queue.update_task(
                task["id"],
                status="cancelled",
                error_message=reason,
                completed_at=datetime.now(UTC).isoformat(),
            )

            # 4. 清理不完整数据
            self.queue.cleanup_incomplete_data(task["id"])

            logger.info(f"任务已取消: {task['id']}, 原因: {reason}")

        self.current_process = None
        self.current_task = None
        return True

    def _run_loop(self) -> None:
        """主循环（带全局异常处理）"""
        while not self._stop_event.is_set():
            try:
                task = self.queue.dequeue()
                if task:
                    self._execute(task)
                else:
                    # 队列为空，等待 1 秒
                    self._stop_event.wait(timeout=1)
            except Exception as e:
                # 捕获所有异常，防止线程崩溃
                logger.error(f"Executor 主循环异常: {e}", exc_info=True)
                # 清理当前任务状态
                if self.current_task:
                    try:
                        self.queue.update_task(
                            self.current_task["id"],
                            status="failed",
                            error_message=f"Executor 异常: {e}",
                            completed_at=datetime.now(UTC).isoformat(),
                        )
                    except Exception:
                        pass
                    self.current_task = None
                    self.current_process = None
                # 短暂等待后继续
                self._stop_event.wait(timeout=1)

    def _execute(self, task: dict) -> None:
        """执行单个任务"""
        self.current_task = task

        log_file = self.logs_dir / f"{task['id']}.log"

        logger.info(f"开始执行任务: {task['id']}, job_id: {task['job_id']}")

        try:
            with open(log_file, "w") as f:
                # 使用 sys.executable 确保使用正确的 Python 解释器
                self.current_process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "arxiv_monitor",
                        "--job-id",
                        task["job_id"],
                        "--task-id",
                        task["id"],
                    ],
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    cwd=Path(__file__).parent.parent.parent.parent.parent,
                )

                # 更新 PID 和日志路径（同时更新内存中的 current_task）
                self.current_task["pid"] = self.current_process.pid
                self.current_task["log_file"] = str(log_file)
                self.queue.update_task(
                    task["id"],
                    pid=self.current_process.pid,
                    log_file=str(log_file),
                )

                # 等待完成
                return_code = self.current_process.wait()

            # 更新最终状态（带终态保护）
            status = "completed" if return_code == 0 else "failed"
            error_msg = None if return_code == 0 else f"Exit code: {return_code}"

            self._write_final_status(
                task["id"],
                status=status,
                error_message=error_msg,
            )

            # 更新 job 的最后运行信息
            self.queue.update_job_last_run(
                task["job_id"],
                last_run_at=datetime.now(UTC).isoformat(),
                last_run_status=status,
            )

            logger.info(
                f"任务完成: {task['id']}, status: {status}, return_code: {return_code}"
            )

        except Exception as e:
            logger.error(f"任务执行异常: {task['id']}, error: {e}")
            self._write_final_status(
                task["id"],
                status="failed",
                error_message=str(e),
            )
        finally:
            self.current_process = None
            self.current_task = None

    def _write_final_status(
        self,
        task_id: str,
        status: str,
        error_message: str | None = None,
    ) -> None:
        """
        写入最终状态（带终态保护）

        Phase 1 新增：Executor 写最终状态前先读 DB 状态，
        若已是终态（cancelled/completed/failed）则不覆盖。
        """
        current_status = self.queue.get_task_status(task_id)

        # 终态保护：已是终态时不覆盖
        if current_status in ("cancelled", "completed", "failed"):
            logger.info(
                f"Task {task_id} already in terminal state '{current_status}', "
                f"skip writing '{status}'"
            )
            return

        self.queue.update_task(
            task_id,
            status=status,
            error_message=error_message,
            completed_at=datetime.now(UTC).isoformat(),
        )

    def is_running(self, task_id: str) -> bool:
        """检查指定任务是否正在运行"""
        return (
            self.current_task is not None
            and self.current_task.get("id") == task_id
            and self.current_process is not None
        )


def is_process_alive(pid: int) -> bool:
    """检查进程是否存活"""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def kill_process(pid: int, timeout: float = 5.0) -> None:
    """终止进程"""
    import time

    try:
        os.kill(pid, signal.SIGTERM)
        # 等待进程退出
        for _ in range(int(timeout * 10)):
            if not is_process_alive(pid):
                return
            time.sleep(0.1)
        # 强制杀死
        os.kill(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
