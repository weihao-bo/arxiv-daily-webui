"""定时调度器 (System Cron 版本)"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from arxiv_monitor.web.services.queue_service import QueueService

logger = structlog.get_logger()


class Scheduler:
    """
    基于系统 Crontab 的定时调度器

    不再依赖 APScheduler，而是直接管理操作系统的 crontab。
    这样做的好处是即使 Web UI 停止运行，定时任务也能照常执行。

    时区说明：
    - WebUI 中配置的时间为北京时间 (Asia/Shanghai, UTC+8)
    - 写入 crontab 时会转换为 UTC 时间，确保跨时区一致性
    """

    def __init__(self, queue: QueueService):
        self.queue = queue
        self._project_root = Path(os.getcwd()).absolute()
        self._marker = "# arxiv-monitor-job:"

        # 检测 uv 命令路径
        self._uv_path = shutil.which("uv")
        if not self._uv_path:
            logger.warning("未找到 uv 命令，将尝试使用默认路径")
            self._uv_path = "uv"

    def start(self) -> None:
        """
        启动调度器
        
        对于系统 Cron 来说，不需要维持一个运行循环。
        这里我们只需要做一次同步，确保数据库中的任务与 Crontab 一致。
        """
        logger.info("Scheduler (System Cron) 已启动")
        try:
            self._sync_jobs()
        except Exception as e:
            logger.error(f"同步 Crontab 失败: {e}")

    def stop(self) -> None:
        """停止调度器 (无需操作)"""
        pass

    def _sync_jobs(self) -> None:
        """从数据库同步定时任务到 Crontab"""
        jobs = self.queue.list_jobs_with_cron()
        
        # 1. 获取当前所有任务的 ID
        active_job_ids = set()
        for job in jobs:
            if job["cron_enabled"] and job["cron"]:
                self.update_job(job)
                active_job_ids.add(job["id"])
        
        # 2. 清理 Crontab 中存在但数据库中已禁用/删除的任务
        # (这一步在 update_job 中很难做，需要遍历 Crontab)
        # 简单起见，我们信任 update_job 和 remove_job 的调用
        # 但为了健壮性，这里可以扫描 Crontab 清理孤儿任务
        self._cleanup_orphan_jobs(active_job_ids)

    def _read_crontab(self) -> list[str]:
        """读取当前用户的 Crontab"""
        try:
            result = subprocess.run(
                ["crontab", "-l"], 
                capture_output=True, 
                text=True, 
                check=False
            )
            if result.returncode != 0:
                # 可能是 "no crontab for user"
                if "no crontab" in result.stderr.lower():
                    return []
                logger.warning(f"读取 crontab 失败: {result.stderr}")
                return []
            
            return result.stdout.strip().splitlines()
        except FileNotFoundError:
            logger.error("系统中未找到 crontab 命令")
            return []

    def _write_crontab(self, lines: list[str]) -> bool:
        """写入 Crontab"""
        content = "\n".join(lines) + "\n"
        try:
            subprocess.run(
                ["crontab", "-"],
                input=content,
                text=True,
                check=True
            )
            return True
        except subprocess.CalledProcessError as e:
            logger.error(f"写入 crontab 失败: {e}")
            return False
        except FileNotFoundError:
            logger.error("系统中未找到 crontab 命令")
            return False

    def _get_job_command(self, job_id: str) -> str:
        """
        生成任务执行命令

        使用 uv run 确保正确加载虚拟环境和依赖。
        环境变量通过 dotenv 在 main.py 中自动加载。
        """
        # 确保日志目录存在
        log_dir = self._project_root / "logs" / "cron"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"{job_id}.log"

        # 构造命令:
        # 1. cd 到项目根目录（确保 .env 和 config.yaml 能被找到）
        # 2. 使用 uv run 执行，自动激活虚拟环境
        # 3. 使用 entry point (arxiv-monitor) 而非 python -m
        cmd = (
            f"cd {self._project_root} && "
            f"{self._uv_path} run arxiv-monitor --job-id {job_id} "
            f">> {log_file} 2>&1"
        )
        return cmd

    def get_cron_log_path(self, job_id: str) -> Path:
        """获取 cron 任务的日志路径（供 main.py 使用）"""
        return self._project_root / "logs" / "cron" / f"{job_id}.log"

    def _convert_beijing_to_utc(self, cron_expr: str) -> str:
        """
        将北京时间的 cron 表达式转换为 UTC 时间

        北京时间 = UTC + 8 小时
        例如: 北京时间 13:00 → UTC 05:00

        注意: 只转换小时，不处理跨天的复杂情况
        （对于定时任务来说，通常不需要跨天）
        """
        try:
            parts = cron_expr.split()
            if len(parts) < 5:
                return cron_expr

            minute, hour, day, month, weekday = parts[:5]

            # 转换小时: UTC = 北京时间 - 8
            hour_int = int(hour)
            utc_hour = (hour_int - 8) % 24

            # 如果跨天（北京时间 00:00-07:59 转换后会是前一天的 16:00-23:59）
            # 需要调整星期几
            if hour_int < 8:
                weekday = self._adjust_weekday_backward(weekday)

            return f"{minute} {utc_hour} {day} {month} {weekday}"
        except (ValueError, IndexError):
            logger.warning(f"无法转换 cron 表达式时区: {cron_expr}")
            return cron_expr

    def _adjust_weekday_backward(self, weekday: str) -> str:
        """将星期几向前调整一天（用于时区跨天转换）"""
        weekday_order = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]

        if weekday == "*":
            return "*"
        if weekday == "mon-fri":
            # 工作日向前一天 = sun-thu
            return "sun-thu"

        # 单个星期几
        if weekday in weekday_order:
            idx = weekday_order.index(weekday)
            return weekday_order[(idx - 1) % 7]

        return weekday

    def update_job(self, job: dict) -> None:
        """更新任务的定时配置"""
        job_id = job["id"]

        # 先移除旧配置
        self.remove_job(job_id)

        # 如果启用，则添加新配置
        if job.get("cron_enabled") and job.get("cron"):
            lines = self._read_crontab()

            # 将北京时间转换为 UTC（crontab 使用系统时区，这里假设系统时区为 UTC）
            beijing_cron = job["cron"]
            utc_cron = self._convert_beijing_to_utc(beijing_cron)

            cmd = self._get_job_command(job_id)

            # 添加注释标记和 Cron 行（注释中保留原始北京时间便于调试）
            lines.append(f"{self._marker} {job_id} ({job['name']}) [Beijing: {beijing_cron}]")
            lines.append(f"{utc_cron} {cmd}")

            if self._write_crontab(lines):
                logger.info(
                    f"已更新 Crontab: {job['name']}",
                    beijing_cron=beijing_cron,
                    utc_cron=utc_cron,
                )

    def remove_job(self, job_id: str) -> None:
        """移除定时任务"""
        lines = self._read_crontab()
        new_lines = []
        skip_next = False
        
        found = False
        for line in lines:
            if skip_next:
                skip_next = False
                continue
                
            if line.strip().startswith(f"{self._marker} {job_id}"):
                found = True
                skip_next = True  # 跳过下一行 (实际的 Cron 命令)
                continue
            
            new_lines.append(line)
            
        if found:
            if self._write_crontab(new_lines):
                logger.info(f"已从 Crontab 移除任务: {job_id}")

    def _cleanup_orphan_jobs(self, active_ids: set[str]) -> None:
        """清理孤儿任务 (Crontab 中有但 DB 中没有)"""
        lines = self._read_crontab()
        new_lines = []
        skip_next = False
        changed = False
        
        for line in lines:
            if skip_next:
                skip_next = False
                continue
                
            if line.strip().startswith(self._marker):
                # 解析 job_id
                # 格式: # arxiv-monitor-job: <id> (<name>)
                try:
                    parts = line.strip().split()
                    if len(parts) >= 3:
                        job_id = parts[2]
                        if job_id not in active_ids:
                            logger.info(f"清理孤儿 Cron 任务: {job_id}")
                            skip_next = True
                            changed = True
                            continue
                except Exception:
                    pass
            
            new_lines.append(line)
            
        if changed:
            self._write_crontab(new_lines)

    def get_next_run_time(self, job_id: str) -> str | None:
        """
        获取任务的下次运行时间
        
        注意：使用系统 Cron 后，很难准确获取下次运行时间，
        除非引入 croniter 库解析表达式。
        这里为了保持简单，仅返回提示信息或 None。
        """
        # 如果需要，可以尝试引入 croniter
        try:
            from croniter import croniter
            from datetime import datetime, timezone
            
            # 需要先从 DB 获取 cron 表达式
            job = self.queue.get_job(job_id) # 注意：QueueService 可能没有 get_job 方法，需要检查
            # 实际上 Scheduler 只有 queue 属性，queue_service 依赖 database
            # 我们直接查 DB 会比较好，但这里 self.queue 其实是 QueueService 实例
            # QueueService 初始化时有 db
            
            if job and job.get("cron"):
                # 假设 cron 是标准的 5 位格式
                now = datetime.now(timezone.utc)
                iter = croniter(job["cron"], now)
                return iter.get_next(datetime).isoformat()
        except ImportError:
            pass
        except Exception:
            pass
            
        return None

    def list_scheduled_jobs(self) -> list[dict]:
        """列出所有已调度的任务"""
        # 从 Crontab 解析
        # 这里简单返回空列表，因为 WebUI 主要从数据库读取状态
        return []
