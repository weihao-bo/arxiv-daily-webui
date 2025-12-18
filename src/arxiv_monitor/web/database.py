"""Web UI 专用数据库操作"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

import structlog

logger = structlog.get_logger()


class WebDatabase:
    """Web UI 数据库管理"""

    def __init__(self, db_path: str | Path = "./data/monitor.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = Lock()
        self._migrate()

    @contextmanager
    def _get_connection(self):
        """获取数据库连接"""
        conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=10.0,
        )
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _migrate(self) -> None:
        """数据库迁移（首次启动 Web UI 时执行）"""
        with self._get_connection() as conn:
            # 启用 WAL 模式
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")

            # 1. 创建 jobs 表
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    description TEXT,
                    priority INTEGER DEFAULT 5,

                    -- 基础配置
                    topic TEXT NOT NULL,
                    time_range TEXT DEFAULT 'week',
                    start_date TEXT,
                    end_date TEXT,

                    -- 分析配置
                    analysis_mode TEXT DEFAULT 'abstract_only',
                    pdf_max_pages INTEGER DEFAULT 20,
                    pdf_max_chars INTEGER DEFAULT 50000,

                    -- 报告配置
                    min_relevance INTEGER DEFAULT 3,

                    -- arXiv 分类
                    arxiv_categories TEXT,

                    -- LLM 配置 (可覆盖全局)
                    llm_keyword_model TEXT,
                    llm_analysis_model TEXT,
                    llm_temperature REAL,
                    llm_max_concurrent INTEGER,

                    -- 邮件配置
                    email_enabled BOOLEAN DEFAULT FALSE,
                    email_recipients TEXT,

                    -- 飞书配置
                    lark_enabled BOOLEAN DEFAULT FALSE,
                    lark_webhook_url TEXT,
                    lark_webhook_urls TEXT,

                    -- 定时配置
                    cron TEXT,
                    cron_enabled BOOLEAN DEFAULT FALSE,
                    cron_timezone TEXT DEFAULT 'Asia/Shanghai',

                    -- 元信息
                    last_run_at TEXT,
                    last_run_status TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                )
            """)

            # 2. 创建 task_queue 表
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_queue (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    status TEXT DEFAULT 'pending',
                    trigger_type TEXT DEFAULT 'manual',

                    -- 执行信息
                    pid INTEGER,
                    log_file TEXT,

                    -- 统计
                    papers_fetched INTEGER DEFAULT 0,
                    papers_new INTEGER DEFAULT 0,
                    papers_analyzed INTEGER DEFAULT 0,
                    papers_failed INTEGER DEFAULT 0,
                    papers_selected INTEGER DEFAULT 0,
                    error_message TEXT,

                    -- Phase 1 新增字段
                    config_snapshot TEXT,
                    progress INTEGER DEFAULT 0,
                    current_stage TEXT,
                    stage_detail TEXT,
                    heartbeat_at TEXT,

                    -- 时间 (UTC)
                    queued_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    started_at TEXT,
                    completed_at TEXT,

                    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
                )
            """)

            # 3. 创建 global_settings 表
            conn.execute("""
                CREATE TABLE IF NOT EXISTS global_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                )
            """)

            # 4. 创建索引
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_status ON task_queue(status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_priority "
                "ON task_queue(priority, queued_at)"
            )

            # 5. 为现有表添加 job_id 和 task_id 字段
            for column in ["job_id", "task_id"]:
                try:
                    conn.execute(f"ALTER TABLE analyses ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # 5.1 为 jobs 表添加 lark_webhook_urls 字段（支持多个飞书 webhook）
            try:
                conn.execute("ALTER TABLE jobs ADD COLUMN lark_webhook_urls TEXT")
            except sqlite3.OperationalError:
                pass  # 字段已存在

            # 5.2 添加高级选项字段
            for column, default in [
                ("force_reanalysis", "0"),
                ("allow_resend", "0"),
                ("force_send_report", "0"),
            ]:
                try:
                    conn.execute(
                        f"ALTER TABLE jobs ADD COLUMN {column} BOOLEAN DEFAULT {default}"
                    )
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            try:
                conn.execute("ALTER TABLE run_logs ADD COLUMN job_id TEXT")
            except sqlite3.OperationalError:
                pass

            # 5.3 添加 arXiv 分类字段（无默认值，避免 SQLite 限制）
            try:
                conn.execute("ALTER TABLE jobs ADD COLUMN arxiv_categories TEXT")
            except sqlite3.OperationalError:
                pass  # 字段已存在

            # 5.4 Phase 1 新增字段迁移（task_queue 表）
            phase1_columns = [
                ("config_snapshot", "TEXT"),
                ("progress", "INTEGER DEFAULT 0"),
                ("current_stage", "TEXT"),
                ("stage_detail", "TEXT"),
                ("heartbeat_at", "TEXT"),
                ("papers_selected", "INTEGER DEFAULT 0"),
            ]
            for column, col_type in phase1_columns:
                try:
                    conn.execute(
                        f"ALTER TABLE task_queue ADD COLUMN {column} {col_type}"
                    )
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # 5.5 Phase 3 粗排配置字段迁移（jobs 表）
            # 默认值为 NULL，不启用粗排，避免历史 job 被动开启
            phase3_job_columns = [
                ("coarse_rank_enabled", "BOOLEAN"),  # 已弃用，保留兼容性
                ("coarse_rank_threshold", "INTEGER"),
                ("coarse_rank_top_k", "INTEGER"),
            ]
            for column, col_type in phase3_job_columns:
                try:
                    conn.execute(
                        f"ALTER TABLE jobs ADD COLUMN {column} {col_type}"
                    )
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # 5.6 方案 A 新增字段：max_analysis_papers（已弃用，改用 abstract_rank_top_k）
            try:
                conn.execute("ALTER TABLE jobs ADD COLUMN max_analysis_papers INTEGER")
            except sqlite3.OperationalError:
                pass  # 字段已存在

            # 5.9 摘要分析筛选配置字段
            abstract_rank_columns = [
                ("abstract_rank_threshold", "INTEGER"),  # 摘要分析阈值 1-5
                ("abstract_rank_top_k", "INTEGER"),  # 摘要分析后选多少篇进入 PDF 分析
            ]
            for column, col_type in abstract_rank_columns:
                try:
                    conn.execute(
                        f"ALTER TABLE jobs ADD COLUMN {column} {col_type}"
                    )
                except sqlite3.OperationalError:
                    pass  # 字段已存在

            # 5.10 迁移 max_analysis_papers → abstract_rank_top_k（一次性迁移）
            conn.execute("""
                UPDATE jobs
                SET abstract_rank_top_k = max_analysis_papers
                WHERE abstract_rank_top_k IS NULL
                  AND max_analysis_papers IS NOT NULL
            """)

            # 5.7 阈值迁移标记字段（用于区分旧值/新值，避免二次迁移）
            try:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN threshold_migrated BOOLEAN DEFAULT 0"
                )
            except sqlite3.OperationalError:
                pass  # 字段已存在

            # 5.8 阈值迁移：1-10 → 1-5（一次性迁移，仅对未迁移的记录执行）
            # 迁移公式: new = ceil(old / 2) = (old + 1) / 2 (整数除法)
            # 10→5, 9→5, 8→4, 7→4, 6→3, 5→3, 4→2, 3→2, 2→1, 1→1
            conn.execute("""
                UPDATE jobs
                SET coarse_rank_threshold =
                    CAST((COALESCE(coarse_rank_threshold, 4) + 1) / 2 AS INTEGER),
                    threshold_migrated = 1
                WHERE (threshold_migrated IS NULL OR threshold_migrated = 0)
                  AND coarse_rank_threshold IS NOT NULL
            """)

            # 5.9 Cron 表达式迁移：数字格式 → 字符串格式
            # APScheduler 使用 ISO 标准 (0=周一)，而不是标准 cron (0=周日)
            # 需要将 "1-5" 改为 "mon-fri"，"0" 改为 "mon" 等
            cron_day_mapping = {
                "1-5": "mon-fri",  # 工作日
                "0": "mon",
                "1": "tue",
                "2": "wed",
                "3": "thu",
                "4": "fri",
                "5": "sat",
                "6": "sun",
            }
            cursor = conn.execute(
                "SELECT id, cron FROM jobs WHERE cron IS NOT NULL"
            )
            for row in cursor.fetchall():
                job_id, cron = row["id"], row["cron"]
                if cron:
                    parts = cron.split()
                    if len(parts) == 5:
                        old_weekday = parts[4]
                        # 只迁移数字格式的 cron 表达式
                        if old_weekday in cron_day_mapping:
                            new_weekday = cron_day_mapping[old_weekday]
                            new_cron = f"{parts[0]} {parts[1]} {parts[2]} {parts[3]} {new_weekday}"
                            conn.execute(
                                "UPDATE jobs SET cron = ? WHERE id = ?",
                                (new_cron, job_id),
                            )
                            logger.info(
                                f"迁移 cron 表达式: {cron} -> {new_cron}",
                                job_id=job_id,
                            )

            # 6. 为核心表添加新列（核心表可能尚未创建，需要检查）
            # 检查 analyses 表是否存在
            analyses_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='analyses'"
            ).fetchone()
            if analyses_exists:
                # 添加 job_id, task_id 列（如果不存在）
                for column in ["job_id", "task_id"]:
                    try:
                        conn.execute(f"ALTER TABLE analyses ADD COLUMN {column} TEXT")
                    except sqlite3.OperationalError:
                        pass  # 列已存在
                # 创建索引
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_analyses_job_id ON analyses(job_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_analyses_task_id ON analyses(task_id)"
                )

            # 检查 run_logs 表是否存在
            run_logs_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='run_logs'"
            ).fetchone()
            if run_logs_exists:
                # 添加 job_id, task_id 列（如果不存在）
                for column in ["job_id", "task_id"]:
                    try:
                        conn.execute(f"ALTER TABLE run_logs ADD COLUMN {column} TEXT")
                    except sqlite3.OperationalError:
                        pass  # 列已存在
                # 创建索引
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_run_logs_job_id ON run_logs(job_id)"
                )
            # Phase 1 新增索引
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_heartbeat ON task_queue(heartbeat_at)"
            )

            # 7. 迁移旧数据（核心表可能尚未创建）
            if analyses_exists:
                conn.execute(
                    "UPDATE analyses SET job_id = '_legacy_' WHERE job_id IS NULL"
                )
            if run_logs_exists:
                conn.execute(
                    "UPDATE run_logs SET job_id = '_legacy_' WHERE job_id IS NULL"
                )

            # 8. 预置全局配置
            defaults = {
                "providers": "{}",
                "llm": json.dumps({
                    "keyword_model": "openai:gpt-5-mini",
                    "analysis_model": "openai:gpt-5-mini",
                }),
                "email": json.dumps({
                    "smtp_server": "smtp.qq.com",
                    "smtp_port": 465,
                    "sender_email": "",
                }),
                "arxiv": json.dumps({
                    "default_categories": ["cs.AI", "cs.CV", "cs.CL", "cs.LG"],
                }),
            }
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO global_settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

        logger.info("数据库迁移完成")

    # ==================== Jobs 操作 ====================

    def create_job(self, **kwargs) -> str:
        """创建任务"""
        job_id = str(uuid.uuid4())
        kwargs["id"] = job_id

        columns = list(kwargs.keys())
        placeholders = ", ".join("?" * len(columns))

        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    f"INSERT INTO jobs ({', '.join(columns)}) VALUES ({placeholders})",
                    list(kwargs.values()),
                )

        return job_id

    def get_job(self, job_id: str) -> dict | None:
        """获取任务"""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_job_by_name(self, name: str) -> dict | None:
        """按名称获取任务"""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE name = ?", (name,)
            ).fetchone()
            return dict(row) if row else None

    def list_jobs(self) -> list[dict]:
        """列出所有任务"""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY priority ASC, created_at DESC"
            ).fetchall()
            return [dict(row) for row in rows]

    def list_jobs_with_cron(self) -> list[dict]:
        """列出所有启用定时的任务"""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE cron_enabled = 1 AND cron IS NOT NULL"
            ).fetchall()
            return [dict(row) for row in rows]

    def update_job(self, job_id: str, **kwargs) -> None:
        """更新任务"""
        if not kwargs:
            return

        kwargs["updated_at"] = datetime.now(UTC).isoformat()
        set_clause = ", ".join(f"{col} = ?" for col in kwargs)

        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    f"UPDATE jobs SET {set_clause} WHERE id = ?",
                    list(kwargs.values()) + [job_id],
                )

    def delete_job(self, job_id: str) -> None:
        """删除任务"""
        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def update_job_last_run(
        self, job_id: str, last_run_at: str, last_run_status: str
    ) -> None:
        """更新任务的最后运行信息"""
        self.update_job(
            job_id,
            last_run_at=last_run_at,
            last_run_status=last_run_status,
        )

    # ==================== Task Queue 操作 ====================

    def enqueue(
        self, job_id: str, priority: int, trigger: str = "manual"
    ) -> str:
        """将任务加入队列"""
        task_id = str(uuid.uuid4())

        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO task_queue (id, job_id, priority, trigger_type)
                    VALUES (?, ?, ?, ?)
                    """,
                    (task_id, job_id, priority, trigger),
                )

        return task_id

    def dequeue(self) -> dict | None:
        """
        原子获取队头任务

        使用 UPDATE...RETURNING 确保原子性
        需要 SQLite 3.35+
        """
        with self._write_lock:
            with self._get_connection() as conn:
                # 先检查是否有 running 任务
                running = conn.execute(
                    "SELECT 1 FROM task_queue WHERE status = 'running' LIMIT 1"
                ).fetchone()
                if running:
                    return None

                now = datetime.now(UTC).isoformat()

                # 原子操作：选择并更新
                cursor = conn.execute(
                    """
                    UPDATE task_queue
                    SET status = 'running', started_at = ?
                    WHERE id = (
                        SELECT id FROM task_queue
                        WHERE status = 'pending'
                        ORDER BY priority ASC, queued_at ASC
                        LIMIT 1
                    )
                    RETURNING *
                    """,
                    (now,),
                )

                row = cursor.fetchone()
                return dict(row) if row else None

    def update_task(self, task_id: str, **kwargs) -> None:
        """更新任务状态"""
        if not kwargs:
            return

        set_clause = ", ".join(f"{col} = ?" for col in kwargs)

        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    f"UPDATE task_queue SET {set_clause} WHERE id = ?",
                    list(kwargs.values()) + [task_id],
                )

    def get_task(self, task_id: str) -> dict | None:
        """获取任务"""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM task_queue WHERE id = ?", (task_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_running_tasks(self) -> list[dict]:
        """获取所有 running 状态的任务"""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM task_queue WHERE status = 'running'"
            ).fetchall()
            return [dict(row) for row in rows]

    def has_pending_task(self, job_id: str) -> bool:
        """检查是否有 pending 状态的任务"""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM task_queue WHERE job_id = ? AND status = 'pending' LIMIT 1",
                (job_id,),
            ).fetchone()
            return row is not None

    def list_tasks(
        self,
        status: str | None = None,
        job_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """列出任务队列"""
        query = "SELECT * FROM task_queue WHERE 1=1"
        params: list[Any] = []

        if status:
            query += " AND status = ?"
            params.append(status)
        if job_id:
            query += " AND job_id = ?"
            params.append(job_id)

        query += " ORDER BY queued_at DESC LIMIT ?"
        params.append(limit)

        with self._get_connection() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

    def cancel_task(self, task_id: str) -> bool:
        """取消待执行任务"""
        with self._write_lock:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    """
                    UPDATE task_queue
                    SET status = 'cancelled',
                        completed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ? AND status = 'pending'
                    """,
                    (task_id,),
                )
                return cursor.rowcount > 0

    def cleanup_incomplete_data(self, task_id: str) -> None:
        """清理被终止任务产生的不完整数据"""
        with self._write_lock:
            with self._get_connection() as conn:
                # 删除本次运行的分析结果
                conn.execute(
                    "DELETE FROM analyses WHERE task_id = ?", (task_id,)
                )
                # 删除本次运行的日志记录
                conn.execute(
                    "DELETE FROM run_logs WHERE run_id = ?", (task_id,)
                )

    # ==================== Phase 1 新增方法 ====================

    # 允许原子自增的字段白名单（防止 SQL 注入）
    _ALLOWED_COUNTER_FIELDS = {"papers_analyzed", "papers_failed", "papers_selected"}

    def increment_task_counter(self, task_id: str, field: str) -> None:
        """
        原子自增任务计数器（用于并发 Worker 场景）

        Args:
            task_id: 任务 ID
            field: 字段名，必须在白名单中

        Raises:
            ValueError: 字段不在白名单中
        """
        if field not in self._ALLOWED_COUNTER_FIELDS:
            raise ValueError(
                f"field '{field}' not in allowlist: {self._ALLOWED_COUNTER_FIELDS}"
            )

        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    f"UPDATE task_queue SET {field} = COALESCE({field}, 0) + 1, "
                    f"heartbeat_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                    f"WHERE id = ?",
                    (task_id,),
                )

    def get_task_status(self, task_id: str) -> str | None:
        """
        获取任务状态（用于子进程检查取消信号）

        Args:
            task_id: 任务 ID

        Returns:
            任务状态字符串，任务不存在时返回 None
        """
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT status FROM task_queue WHERE id = ?", (task_id,)
            ).fetchone()
            return row["status"] if row else None

    def get_running_and_pending_tasks(self) -> list[dict]:
        """
        获取运行中和等待中的任务（用于队列页轮询）

        返回按状态（running 优先）和入队时间排序的任务列表
        """
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT tq.*, j.name as job_name
                FROM task_queue tq
                LEFT JOIN jobs j ON tq.job_id = j.id
                WHERE tq.status IN ('running', 'pending')
                ORDER BY
                    CASE tq.status WHEN 'running' THEN 0 ELSE 1 END,
                    tq.queued_at ASC
            """)
            return [dict(row) for row in cursor.fetchall()]

    def cancel_running_task(self, task_id: str) -> bool:
        """
        取消正在运行的任务（兼容 Executor 不可用场景）

        用于 WebUI 取消按钮，当 Executor 不可用时直接更新 DB，
        子进程会在下次 report() 时自检并退出。

        Args:
            task_id: 任务 ID

        Returns:
            是否成功更新状态
        """
        with self._write_lock:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    """
                    UPDATE task_queue
                    SET status = 'cancelled',
                        completed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ? AND status = 'running'
                    """,
                    (task_id,),
                )
                return cursor.rowcount > 0

    # ==================== Global Settings 操作 ====================

    def get_global_settings(self) -> dict[str, str]:
        """获取全局设置"""
        with self._get_connection() as conn:
            rows = conn.execute("SELECT key, value FROM global_settings").fetchall()
            return {row["key"]: row["value"] for row in rows}

    def get_global_setting(self, key: str) -> str | None:
        """获取单个全局设置"""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT value FROM global_settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else None

    def set_global_setting(self, key: str, value: str) -> None:
        """设置全局设置"""
        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO global_settings (key, value, updated_at)
                    VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value),
                )
