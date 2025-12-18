"""队列服务"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from arxiv_monitor.web.database import WebDatabase


class QueueService:
    """执行队列服务（封装 WebDatabase 的队列操作）"""

    def __init__(self, db: WebDatabase):
        self.db = db

    def enqueue(self, job_id: str, priority: int, trigger: str = "manual") -> str:
        """将任务加入队列"""
        return self.db.enqueue(job_id, priority, trigger)

    def dequeue(self) -> dict | None:
        """原子获取队头任务"""
        return self.db.dequeue()

    def update_task(self, task_id: str, **kwargs) -> None:
        """更新任务状态"""
        self.db.update_task(task_id, **kwargs)

    def get_task(self, task_id: str) -> dict | None:
        """获取任务"""
        return self.db.get_task(task_id)

    def get_running_tasks(self) -> list[dict]:
        """获取所有 running 状态的任务"""
        return self.db.get_running_tasks()

    def has_pending_task(self, job_id: str) -> bool:
        """检查是否有 pending 状态的任务"""
        return self.db.has_pending_task(job_id)

    def list_tasks(
        self,
        status: str | None = None,
        job_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """列出任务队列"""
        return self.db.list_tasks(status, job_id, limit)

    def cancel_task(self, task_id: str) -> bool:
        """取消待执行任务"""
        return self.db.cancel_task(task_id)

    def cleanup_incomplete_data(self, task_id: str) -> None:
        """清理被终止任务产生的不完整数据"""
        self.db.cleanup_incomplete_data(task_id)

    def get_job(self, job_id: str) -> dict | None:
        """获取 job 信息"""
        return self.db.get_job(job_id)

    def list_jobs(self) -> list[dict]:
        """列出所有任务"""
        return self.db.list_jobs()

    def list_jobs_with_cron(self) -> list[dict]:
        """列出所有启用定时的任务"""
        return self.db.list_jobs_with_cron()

    def update_job_last_run(
        self, job_id: str, last_run_at: str, last_run_status: str
    ) -> None:
        """更新任务的最后运行信息"""
        self.db.update_job_last_run(job_id, last_run_at, last_run_status)

    # ==================== Phase 1 新增方法 ====================

    def get_task_status(self, task_id: str) -> str | None:
        """获取任务状态（用于终态保护检查）"""
        return self.db.get_task_status(task_id)

    def get_running_and_pending_tasks(self) -> list[dict]:
        """获取运行中和等待中的任务"""
        return self.db.get_running_and_pending_tasks()

    def cancel_running_task(self, task_id: str) -> bool:
        """取消正在运行的任务"""
        return self.db.cancel_running_task(task_id)
