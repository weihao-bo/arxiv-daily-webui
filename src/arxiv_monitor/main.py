"""arXiv 论文监控与分析工具 - 主入口"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console

console = Console()


def parse_args() -> argparse.Namespace:
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description="arXiv 论文监控与分析工具")
    parser.add_argument(
        "--job-id",
        help="从数据库加载任务配置（Web UI 模式）",
    )
    parser.add_argument(
        "--task-id",
        help="任务队列 ID (用于状态更新和数据隔离)",
    )
    return parser.parse_args()


def find_incomplete_run(checkpoint_path: str, db_path: str) -> str | None:
    """
    自动检测是否有未完成的运行

    检测逻辑：
    1. 查询 run_logs 表找到最近一次 status='running' 的记录
    2. 如果存在，返回其 thread_id 用于恢复
    """
    import sqlite3
    from pathlib import Path

    db_file = Path(db_path)
    if not db_file.exists():
        return None

    try:
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        cursor = conn.execute("""
            SELECT thread_id FROM run_logs
            WHERE status = 'running'
            ORDER BY started_at DESC
            LIMIT 1
        """)
        row = cursor.fetchone()
        conn.close()

        if row and row["thread_id"]:
            return row["thread_id"]
    except Exception:
        pass

    return None


async def run_workflow():
    """运行工作流"""
    from arxiv_monitor.core.config import load_config
    from arxiv_monitor.core.database import Database
    from arxiv_monitor.core.logging import setup_logging
    from arxiv_monitor.core.models import ModelManager
    from arxiv_monitor.core.pdf_extractor import PDFExtractor
    from arxiv_monitor.graph.workflow import create_workflow

    # 配置日志
    setup_logging()

    try:
        # 1. 加载并校验配置 (启动自检)
        console.print("[bold blue]正在加载配置...[/bold blue]")
        cfg = load_config("config.yaml")
    except ValueError as e:
        console.print(f"[bold red]配置错误:[/bold red]\n{e}")
        sys.exit(1)
    except FileNotFoundError as e:
        console.print(f"[bold red]文件不存在:[/bold red] {e}")
        sys.exit(1)

    # 2. 初始化组件
    db = Database(cfg.database_path)
    model_manager = ModelManager(cfg)

    pdf_extractor = None
    if cfg.analysis.mode == "with_pdf":
        pdf_extractor = PDFExtractor(cfg.analysis.pdf)

    # 3. 自动检测断点续跑
    incomplete_thread_id = find_incomplete_run(
        cfg.checkpoint_path,
        cfg.database_path,
    )

    if incomplete_thread_id:
        console.print(
            f"[yellow]检测到未完成的运行: {incomplete_thread_id}[/yellow]"
        )
        console.print("[yellow]自动从断点恢复...[/yellow]")
        thread_id = incomplete_thread_id
        # 恢复时使用原 thread_id 作为目录名
        run_id = incomplete_thread_id
    else:
        # 新运行
        run_id = datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S")
        thread_id = run_id

    output_dir = Path(cfg.output_dir) / run_id
    output_dir.mkdir(parents=True, exist_ok=True)

    console.print("[bold blue]启动 arXiv Monitor[/bold blue]")
    console.print(f"   主题: {cfg.topic}")
    console.print(f"   时间范围: {cfg.time_range}")
    console.print(f"   分析模式: {cfg.analysis.mode}")
    console.print(f"   输出目录: {output_dir}")
    console.print(f"   运行 ID: {run_id}")

    # 4. 构建工作流 (不使用 checkpointer 简化测试)
    workflow = create_workflow(checkpoint_path=None)

    # 5. 记录运行开始
    started_at = datetime.now(UTC)
    db.save_run_log(
        run_id=run_id,
        thread_id=thread_id,
        topic=cfg.topic,
        time_range=cfg.time_range,
        model_keyword=cfg.llm.keyword_model,
        model_analysis=cfg.llm.analysis_model,
        started_at=started_at.isoformat(),
        status="running",
    )

    initial_state = {
        "topic": cfg.topic,
        "time_range": cfg.time_range,
        "run_id": run_id,
        "analysis_mode": cfg.analysis.mode,
        "reanalysis": getattr(cfg.reanalysis, "force", False),
        "trigger_type": "manual",  # CLI 模式总是手动执行，不去重
        "all_papers": [],
        "new_papers": [],
        "selected_papers": [],  # Phase 3: 粗排后入选的论文
        "pdf_papers": [],  # 摘要分析后入选 PDF 深度分析的论文
        "date_adjustment_note": None,  # 周末调整说明
        "analyses": [],
        "failed_analyses": [],
        "emails_sent": [],
        "lark_sent": False,
        "lark_error": None,
        "errors": [],
        "started_at": started_at,
        "topic_intent": None,  # 替代 keywords
        "report_md_path": None,
        "report_html_path": None,
        "completed_at": None,
    }

    # 6. 执行工作流
    configurable = {
        "cfg": cfg,
        "db": db,
        "model_manager": model_manager,
        "pdf_extractor": pdf_extractor,
        "output_dir": output_dir,
        "run_id": run_id,
    }

    try:
        # 使用 astream 模式以便观察进度
        result = None
        async for event in workflow.astream(
            initial_state,
            config={
                "configurable": {
                    **configurable,
                    "thread_id": thread_id,  # Checkpoint 需要
                },
            },
        ):
            # 打印节点执行进度
            for node_name, node_output in event.items():
                if node_name != "__end__":
                    console.print(f"   [dim]✓ {node_name}[/dim]")
            # 获取最终状态（__end__ 含完整 state）
            result = event.get("__end__", node_output)

        # 更新运行日志为完成
        final_analyses = result.get("analyses", []) if result else []
        final_failed = result.get("failed_analyses", []) if result else []
        final_all = result.get("all_papers", []) if result else []
        final_new = result.get("new_papers", []) if result else []

        db.save_run_log(
            run_id=run_id,
            status="completed",
            completed_at=datetime.now(UTC).isoformat(),
            papers_fetched=len(final_all),
            papers_new=len(final_new),
            papers_analyzed=len(final_analyses),
            papers_failed=len(final_failed),
        )

        # 7. 输出结果
        console.print()
        if result and result.get("report_md_path"):
            console.print(
                f"[green]完成! 报告已保存到: {result['report_md_path']}[/green]"
            )
        else:
            console.print("[yellow]没有新论文需要分析[/yellow]")

        if result and result.get("emails_sent"):
            console.print(
                f"[green]邮件已发送到: {', '.join(result['emails_sent'])}[/green]"
            )

        if result and result.get("failed_analyses"):
            console.print(
                f"[yellow]{len(result['failed_analyses'])} 篇论文分析失败[/yellow]"
            )

    except Exception as e:
        console.print(f"\n[bold red]执行失败: {e}[/bold red]")
        console.print("[yellow]下次运行将自动从断点恢复[/yellow]")

        # 记录错误，但保持 status='running' 以便下次恢复
        db.save_run_log(
            run_id=run_id,
            errors=str(e),
        )
        raise


async def run_with_job_id(job_id: str, task_id: str | None = None) -> None:
    """从数据库加载任务配置并运行（Web UI 模式）"""
    import json
    import os

    from arxiv_monitor.core.config import Config
    from arxiv_monitor.core.database import Database
    from arxiv_monitor.core.logging import setup_logging
    from arxiv_monitor.core.models import ModelManager
    from arxiv_monitor.core.pdf_extractor import PDFExtractor
    from arxiv_monitor.core.progress import ProgressReporter, TaskCancelledError
    from arxiv_monitor.graph.workflow import create_workflow
    from arxiv_monitor.web.database import WebDatabase

    # 配置日志
    setup_logging()

    # 0. 初始化数据库连接 (子进程内创建，不跨进程传递)
    web_db = WebDatabase()

    # 1. 获取任务配置
    job = web_db.get_job(job_id)
    if not job:
        console.print(f"[bold red]任务不存在: {job_id}[/bold red]")
        sys.exit(1)

    # 如果没有提供 task_id，说明是由外部（如 cron）触发
    # 需要主动创建一个 task 记录，以便 WebUI 能看到
    if task_id is None:
        console.print("[bold yellow]未提供 task_id，自动创建任务记录...[/bold yellow]")
        # 默认使用 job 的 priority
        priority = job.get("priority", 5)
        # 外部触发默认为 scheduled
        task_id = web_db.enqueue(
            job_id,
            priority=priority,
            trigger="scheduled"
        )

        # 设置 cron 日志路径（与 scheduler.py 中的路径一致）
        project_root = Path(os.getcwd()).absolute()
        cron_log_dir = project_root / "logs" / "cron"
        cron_log_dir.mkdir(parents=True, exist_ok=True)
        cron_log_file = cron_log_dir / f"{job_id}.log"

        # 立即更新状态为 running，并设置 log_file
        web_db.update_task(
            task_id,
            status="running",
            started_at=datetime.now(UTC).isoformat(),
            pid=os.getpid(),
            log_file=str(cron_log_file),
        )
        console.print(f"[bold green]已创建任务: {task_id}[/bold green]")

    # 2. 获取全局设置
    global_settings = web_db.get_global_settings()

    # 3. 构建配置 (配置冻结点)
    cfg = Config.from_job(job, global_settings)

    console.print("[bold blue]启动 arXiv Monitor (Web UI 模式)[/bold blue]")
    console.print(f"   任务名称: {job['name']}")
    console.print(f"   主题: {cfg.topic}")
    console.print(f"   时间范围: {cfg.time_range}")
    console.print(f"   分析模式: {cfg.analysis.mode}")

    # 4. 初始化组件
    db = Database(cfg.database_path)
    model_manager = ModelManager(cfg)

    pdf_extractor = None
    if cfg.analysis.mode == "with_pdf":
        pdf_extractor = PDFExtractor(cfg.analysis.pdf)

    # 使用 task_id 作为 run_id（如果提供）
    run_id = task_id or datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S")
    thread_id = run_id

    # 获取 trigger_type（用于决定是否去重）
    trigger_type = "manual"  # 默认为手动执行
    if task_id:
        task = web_db.get_task(task_id)
        if task:
            trigger_type = task.get("trigger_type", "manual")

    output_dir = Path(cfg.output_dir) / run_id
    output_dir.mkdir(parents=True, exist_ok=True)

    console.print(f"   输出目录: {output_dir}")
    console.print(f"   运行 ID: {run_id}")

    # 5. 判断运行模式并创建 ProgressReporter
    if task_id is None:
        # 这种情况现在应该不会发生了，因为上面会自动创建 task_id
        # 但为了代码健壮性，保留 fallback
        reporter = ProgressReporter(task_id=None, db=None)
    else:
        # Web UI 模式：写 config_snapshot、启用进度上报
        try:
            snapshot = cfg.model_dump()
            snapshot["_task_id"] = task_id
            snapshot["_job_id"] = job_id
            snapshot["_frozen_at"] = datetime.now(UTC).isoformat()
            web_db.update_task(task_id, config_snapshot=json.dumps(snapshot))
        except Exception as e:
            # snapshot 写失败：任务应标记 failed
            web_db.update_task(
                task_id,
                status="failed",
                error_message=f"config_snapshot 写入失败: {e}",
                completed_at=datetime.now(UTC).isoformat(),
            )
            raise

        reporter = ProgressReporter(task_id, web_db)
        reporter.report(stage="init", progress=0)  # 立即写一次心跳

    # 6. 构建工作流
    workflow = create_workflow(checkpoint_path=None)

    # 7. 记录运行开始
    started_at = datetime.now(UTC)
    db.save_run_log(
        run_id=run_id,
        thread_id=thread_id,
        topic=cfg.topic,
        time_range=cfg.time_range,
        model_keyword=cfg.llm.keyword_model,
        model_analysis=cfg.llm.analysis_model,
        started_at=started_at.isoformat(),
        status="running",
        job_id=job_id,
    )

    console.print(f"   触发方式: {trigger_type}")

    initial_state = {
        "topic": cfg.topic,
        "time_range": cfg.time_range,
        "run_id": run_id,
        "analysis_mode": cfg.analysis.mode,
        "reanalysis": getattr(cfg.reanalysis, "force", False),
        "trigger_type": trigger_type,  # "manual" | "scheduled" - 用于决定是否去重
        "all_papers": [],
        "new_papers": [],
        "selected_papers": [],  # Phase 3: 粗排后入选的论文
        "pdf_papers": [],  # 摘要分析后入选 PDF 深度分析的论文
        "date_adjustment_note": None,  # 周末调整说明
        "analyses": [],
        "failed_analyses": [],
        "emails_sent": [],
        "lark_sent": False,
        "lark_error": None,
        "errors": [],
        "started_at": started_at,
        "topic_intent": None,  # 替代 keywords
        "report_md_path": None,
        "report_html_path": None,
        "completed_at": None,
    }

    # 8. 执行工作流
    configurable = {
        "cfg": cfg,
        "db": db,
        "model_manager": model_manager,
        "pdf_extractor": pdf_extractor,
        "output_dir": output_dir,
        "run_id": run_id,
        "job_id": job_id,
        "task_id": task_id,
        "reporter": reporter,  # Phase 1: 添加进度上报器
    }

    try:
        result = None
        async for event in workflow.astream(
            initial_state,
            config={
                "configurable": {
                    **configurable,
                    "thread_id": thread_id,
                },
            },
        ):
            for node_name, node_output in event.items():
                if node_name != "__end__":
                    console.print(f"   [dim]✓ {node_name}[/dim]")
            result = event.get("__end__", node_output)

        # 更新运行日志为完成
        final_analyses = result.get("analyses", []) if result else []
        final_failed = result.get("failed_analyses", []) if result else []
        final_all = result.get("all_papers", []) if result else []
        final_new = result.get("new_papers", []) if result else []

        db.save_run_log(
            run_id=run_id,
            status="completed",
            completed_at=datetime.now(UTC).isoformat(),
            papers_fetched=len(final_all),
            papers_new=len(final_new),
            papers_analyzed=len(final_analyses),
            papers_failed=len(final_failed),
        )

        # 更新 task_queue 统计和最终状态
        if task_id:
            reporter.report(
                stage="completed",
                progress=100,
                papers_fetched=len(final_all),
                papers_new=len(final_new),
                check_cancelled=False,  # 完成时不需要检查取消
            )

        # 输出结果
        console.print()
        if result and result.get("report_md_path"):
            console.print(
                f"[green]完成! 报告已保存到: {result['report_md_path']}[/green]"
            )
        else:
            console.print("[yellow]没有新论文需要分析[/yellow]")

        if result and result.get("emails_sent"):
            console.print(
                f"[green]邮件已发送到: {', '.join(result['emails_sent'])}[/green]"
            )

        if result and result.get("failed_analyses"):
            console.print(
                f"[yellow]{len(result['failed_analyses'])} 篇论文分析失败[/yellow]"
            )

    except TaskCancelledError:
        # 任务被用户取消
        console.print("[yellow]任务已被取消[/yellow]")
        db.save_run_log(
            run_id=run_id,
            status="cancelled",
            errors="用户取消",
            completed_at=datetime.now(UTC).isoformat(),
        )
        # 不覆盖 DB 状态，保持 cancelled
        sys.exit(0)

    except Exception as e:
        console.print(f"\n[bold red]执行失败: {e}[/bold red]")
        db.save_run_log(
            run_id=run_id,
            errors=str(e),
            status="failed",
            completed_at=datetime.now(UTC).isoformat(),
        )
        raise


def main() -> None:
    """
    arXiv 论文监控与分析工具

    支持两种模式：
    1. 配置文件模式：config.yaml + .env
    2. Web UI 模式：--job-id 从数据库加载配置
    """
    # 加载环境变量
    load_dotenv()

    # 解析命令行参数
    args = parse_args()

    if args.job_id:
        # Web UI 模式
        asyncio.run(run_with_job_id(args.job_id, args.task_id))
    else:
        # 配置文件模式
        asyncio.run(run_workflow())


if __name__ == "__main__":
    main()
