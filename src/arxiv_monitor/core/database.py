"""SQLite 数据库管理 (WAL 模式)"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from arxiv_monitor.schemas.analysis import PaperAnalysis
    from arxiv_monitor.schemas.paper import Paper


class Database:
    """SQLite 数据库管理 (WAL 模式，线程安全写入)"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = Lock()  # 串行写入锁
        self._init_db()

    def _init_db(self) -> None:
        """初始化数据库表并启用 WAL"""
        with self._get_connection() as conn:
            # 启用 WAL 模式 (支持并发读)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")

            conn.executescript("""
                -- 论文表
                CREATE TABLE IF NOT EXISTS papers (
                    arxiv_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    authors TEXT NOT NULL,
                    abstract TEXT NOT NULL,
                    published TEXT NOT NULL,
                    updated TEXT,
                    categories TEXT NOT NULL,
                    primary_category TEXT,
                    pdf_url TEXT NOT NULL,
                    abs_url TEXT NOT NULL,
                    doi TEXT,
                    comment TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                -- 分析结果表
                CREATE TABLE IF NOT EXISTS analyses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    arxiv_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    analysis_mode TEXT NOT NULL,
                    model_used TEXT NOT NULL,
                    one_line_highlight TEXT NOT NULL,
                    motivation TEXT NOT NULL,
                    method TEXT NOT NULL,
                    experiments TEXT NOT NULL,
                    conclusion TEXT NOT NULL,
                    relevance_score INTEGER NOT NULL,
                    tags TEXT NOT NULL,
                    limitations TEXT,
                    job_id TEXT,
                    task_id TEXT,
                    analyzed_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (arxiv_id) REFERENCES papers(arxiv_id)
                );

                -- 运行日志表
                CREATE TABLE IF NOT EXISTS run_logs (
                    run_id TEXT PRIMARY KEY,
                    thread_id TEXT,
                    job_id TEXT,
                    task_id TEXT,
                    topic TEXT NOT NULL,
                    time_range TEXT NOT NULL,
                    keywords_generated TEXT,
                    model_keyword TEXT,
                    model_analysis TEXT,
                    papers_fetched INTEGER DEFAULT 0,
                    papers_new INTEGER DEFAULT 0,
                    papers_analyzed INTEGER DEFAULT 0,
                    papers_failed INTEGER DEFAULT 0,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    status TEXT DEFAULT 'running',
                    errors TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                -- 失败队列表 (用于补偿重试)
                CREATE TABLE IF NOT EXISTS failed_papers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    arxiv_id TEXT NOT NULL,
                    error_message TEXT NOT NULL,
                    retry_count INTEGER DEFAULT 0,
                    last_retry_at TEXT,
                    resolved BOOLEAN DEFAULT FALSE,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                -- 索引
                CREATE INDEX IF NOT EXISTS idx_analyses_arxiv_id ON analyses(arxiv_id);
                CREATE INDEX IF NOT EXISTS idx_analyses_topic ON analyses(topic);
                CREATE INDEX IF NOT EXISTS idx_papers_published ON papers(published);
                CREATE INDEX IF NOT EXISTS idx_failed_papers_run ON failed_papers(run_id);
            """)

            # 迁移：为已存在的表添加新列
            for column in ["job_id", "task_id"]:
                # analyses 表
                try:
                    conn.execute(f"ALTER TABLE analyses ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError:
                    pass  # 列已存在

                # run_logs 表
                try:
                    conn.execute(f"ALTER TABLE run_logs ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError:
                    pass  # 列已存在

    @contextmanager
    def _get_connection(self):
        """获取数据库连接"""
        conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,  # 允许多线程访问
            timeout=10.0,
        )
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def get_analyzed_paper_ids(self, topic: str | None = None) -> set[str]:
        """获取已分析过的论文 ID（按 topic 去重，CLI 模式兼容）"""
        with self._get_connection() as conn:
            if topic:
                cursor = conn.execute(
                    "SELECT DISTINCT arxiv_id FROM analyses WHERE topic = ?",
                    (topic,)
                )
            else:
                cursor = conn.execute("SELECT DISTINCT arxiv_id FROM analyses")
            return {row["arxiv_id"] for row in cursor.fetchall()}

    def get_analyzed_paper_ids_by_job(self, job_id: str) -> set[str]:
        """
        获取指定 job_id 下已分析的论文 ID 集合

        Phase 2 新增：按 job_id 去重，避免不同任务互相污染
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT DISTINCT arxiv_id FROM analyses WHERE job_id = ?",
                (job_id,)
            )
            return {row["arxiv_id"] for row in cursor.fetchall()}

    def get_analyses_for_papers(
        self, arxiv_ids: list[str], topic: str | None = None
    ) -> list[dict]:
        """
        获取指定论文的分析结果（用于强制发送报告时从缓存加载）

        返回最新的分析结果（每篇论文只返回一条）
        """
        if not arxiv_ids:
            return []

        placeholders = ", ".join("?" * len(arxiv_ids))
        with self._get_connection() as conn:
            if topic:
                query = f"""
                    SELECT a.*, p.title
                    FROM analyses a
                    JOIN papers p ON a.arxiv_id = p.arxiv_id
                    WHERE a.arxiv_id IN ({placeholders}) AND a.topic = ?
                    ORDER BY a.analyzed_at DESC
                """
                cursor = conn.execute(query, arxiv_ids + [topic])
            else:
                query = f"""
                    SELECT a.*, p.title
                    FROM analyses a
                    JOIN papers p ON a.arxiv_id = p.arxiv_id
                    WHERE a.arxiv_id IN ({placeholders})
                    ORDER BY a.analyzed_at DESC
                """
                cursor = conn.execute(query, arxiv_ids)

            # 每篇论文只保留最新的分析结果
            seen = set()
            results = []
            for row in cursor.fetchall():
                if row["arxiv_id"] not in seen:
                    seen.add(row["arxiv_id"])
                    results.append(dict(row))
            return results

    def get_all_analyses_for_topic(
        self,
        topic: str,
        job_id: str | None = None,
        limit: int = 100,
        min_published_date: str | None = None,
    ) -> list[dict]:
        """
        获取某个主题/任务下的所有分析结果（用于 force_send 模式）

        优先按 job_id 查询（如果提供），否则按 topic 查询
        返回最新的分析结果（每篇论文只返回一条）
        """
        with self._get_connection() as conn:
            params = []
            if job_id:
                # 优先按 job_id 查询（更准确）
                query = """
                    SELECT a.*, p.title
                    FROM analyses a
                    JOIN papers p ON a.arxiv_id = p.arxiv_id
                    WHERE a.job_id = ?
                """
                params.append(job_id)
            else:
                # 回退到按 topic 查询
                query = """
                    SELECT a.*, p.title
                    FROM analyses a
                    JOIN papers p ON a.arxiv_id = p.arxiv_id
                    WHERE a.topic = ?
                """
                params.append(topic)

            # 添加时间过滤
            if min_published_date:
                query += " AND p.published >= ?"
                params.append(min_published_date)

            query += """
                ORDER BY a.analyzed_at DESC
                LIMIT ?
            """
            params.append(limit * 2)

            cursor = conn.execute(query, params)

            # 每篇论文只保留最新的分析结果
            seen = set()
            results = []
            for row in cursor.fetchall():
                if row["arxiv_id"] not in seen:
                    seen.add(row["arxiv_id"])
                    results.append(dict(row))
                if len(results) >= limit:
                    break
            return results

    def save_paper(self, paper: Paper) -> None:
        """保存论文信息 (线程安全)"""
        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO papers
                    (arxiv_id, title, authors, abstract, published, updated,
                     categories, primary_category, pdf_url, abs_url, doi, comment)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    paper.arxiv_id,
                    paper.title,
                    json.dumps(paper.authors),
                    paper.abstract,
                    paper.published.isoformat(),
                    paper.updated.isoformat() if paper.updated else None,
                    json.dumps(paper.categories),
                    paper.primary_category,
                    paper.pdf_url,
                    paper.abs_url,
                    paper.doi,
                    paper.comment,
                ))

    def save_analysis(
        self,
        analysis: PaperAnalysis,
        topic: str,
        analysis_mode: str,
        model_used: str,
        job_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """保存分析结果 (线程安全)"""
        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute("""
                    INSERT INTO analyses
                    (arxiv_id, topic, analysis_mode, model_used, one_line_highlight,
                     motivation, method, experiments, conclusion, relevance_score,
                     tags, limitations, job_id, task_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    analysis.arxiv_id,
                    topic,
                    analysis_mode,
                    model_used,
                    analysis.one_line_highlight,
                    analysis.motivation,
                    analysis.method,
                    analysis.experiments,
                    analysis.conclusion,
                    analysis.relevance_score,
                    json.dumps(analysis.tags),
                    analysis.limitations,
                    job_id,
                    task_id,
                ))

    def record_failed_paper(
        self,
        run_id: str,
        arxiv_id: str,
        error_message: str,
    ) -> None:
        """记录失败的论文 (线程安全)"""
        with self._write_lock:
            with self._get_connection() as conn:
                conn.execute("""
                    INSERT INTO failed_papers (run_id, arxiv_id, error_message)
                    VALUES (?, ?, ?)
                """, (run_id, arxiv_id, error_message))

    def save_run_log(self, **kwargs) -> None:
        """保存/更新运行日志 (线程安全)"""
        run_id = kwargs.get("run_id")
        if not run_id:
            raise ValueError("save_run_log 需要 run_id")

        update_fields = {k: v for k, v in kwargs.items() if k != "run_id"}

        with self._write_lock:
            with self._get_connection() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM run_logs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()

                if exists:
                    # 仅更新提供的字段，避免触发 NOT NULL 约束
                    if not update_fields:
                        return
                    set_clause = ", ".join(f"{col}=?" for col in update_fields)
                    conn.execute(
                        f"UPDATE run_logs SET {set_clause} WHERE run_id = ?",
                        list(update_fields.values()) + [run_id],
                    )
                else:
                    # 插入时确保必需字段存在
                    required = ["topic", "time_range", "started_at"]
                    missing = [field for field in required if field not in kwargs]
                    if missing:
                        raise ValueError(
                            "save_run_log 插入缺少必要字段: " + ", ".join(missing)
                        )

                    columns = list(kwargs.keys())
                    placeholders = ", ".join("?" * len(columns))
                    conn.execute(
                        f"INSERT INTO run_logs ({', '.join(columns)}) VALUES ({placeholders})",
                        list(kwargs.values()),
                    )
