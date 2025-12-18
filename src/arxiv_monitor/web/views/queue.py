"""执行队列页面 (Phase 1: DB 驱动状态)"""
from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import streamlit as st

# 北京时区 (UTC+8)
BEIJING_TZ = timezone(timedelta(hours=8))

# 状态刷新间隔（秒）
STATUS_REFRESH_INTERVAL = 3


def _utc_to_beijing(utc_str: str | None) -> str:
    """将 UTC 时间字符串转换为北京时间显示"""
    if not utc_str:
        return ""
    try:
        # 解析 ISO 格式的 UTC 时间
        if utc_str.endswith("Z"):
            utc_str = utc_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(utc_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        # 转换为北京时间
        beijing_dt = dt.astimezone(BEIJING_TZ)
        return beijing_dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return utc_str[:19].replace("T", " ")


def _read_log_tail(log_file: str, max_lines: int = 50) -> str:
    """读取日志文件最后 N 行"""
    log_path = Path(log_file)
    if not log_path.exists():
        return ""
    try:
        with open(log_path, errors="replace") as f:
            lines = deque(f, maxlen=max_lines)
        return "".join(lines)
    except Exception:
        return ""


def _get_stage_display(stage: str | None) -> str:
    """获取阶段显示名称"""
    stage_names = {
        "init": "初始化",
        "intent_extraction": "提取意图",
        "keywords": "生成关键词",  # 保留兼容旧任务（历史记录显示）
        "fetching": "抓取论文",
        "deduplicating": "去重处理",
        "coarse_ranking": "粗排筛选",
        "abstract_ranking": "摘要分析",
        "pdf_analysis": "PDF分析",  # 区分：PDF 全文分析
        "analyzing": "逐篇分析",  # 区分：单篇分析中
        "aggregating": "聚合结果",
        "reporting": "生成报告",
        "notifying": "发送通知",
        "completed": "完成",
        "failed": "失败",
        "cancelled": "已取消",
    }
    return stage_names.get(stage or "", stage or "初始化")


def _calculate_running_time(started_at: str | None) -> str:
    """计算运行时长"""
    if not started_at:
        return ""
    try:
        if started_at.endswith("Z"):
            started_at = started_at[:-1] + "+00:00"
        start_time = datetime.fromisoformat(started_at)
        if start_time.tzinfo is None:
            start_time = start_time.replace(tzinfo=UTC)
        elapsed = datetime.now(UTC) - start_time
        minutes, seconds = divmod(int(elapsed.total_seconds()), 60)
        return f"{minutes}:{seconds:02d}"
    except Exception:
        return ""


@st.fragment(run_every=5)  # 历史列表刷新间隔稍长
def _render_history_tasks_fragment(queue, db, status_filter: str) -> None:
    """渲染历史任务列表（自动刷新）"""
    # 任务列表（只显示已完成的历史任务）
    status = None if status_filter == "全部" else status_filter
    tasks = queue.list_tasks(status=status, limit=50)

    # 过滤掉 running 和 pending 状态（已在上面显示）
    history_tasks = [t for t in tasks if t["status"] not in ("running", "pending")]

    if not history_tasks:
        st.info("暂无历史任务")
        return

    # 显示任务列表
    for task in history_tasks:
        _render_history_task_card(task, queue, db)


@st.fragment(run_every=STATUS_REFRESH_INTERVAL)
def _render_running_tasks_fragment(queue, executor, db) -> None:
    """渲染运行中和等待中任务（自动刷新）"""
    # 从 DB 获取状态（不依赖 executor.current_task）
    tasks = queue.get_running_and_pending_tasks()

    running_tasks = [t for t in tasks if t["status"] == "running"]
    pending_tasks = [t for t in tasks if t["status"] == "pending"]

    # 运行中任务
    if running_tasks:
        st.subheader("正在运行")
        for task in running_tasks:
            _render_running_task_card(task, executor, queue, db)
        st.divider()

    # 等待中任务
    if pending_tasks:
        st.subheader("等待中")
        for task in pending_tasks:
            _render_pending_task_card(task, queue, db)
        st.divider()

    if not running_tasks and not pending_tasks:
        st.info("当前没有运行中或等待中的任务")


def _render_running_task_card(task: dict, executor, queue, db) -> None:
    """渲染运行中任务卡片（带进度条）"""
    job = db.get_job(task["job_id"])
    job_name = job["name"] if job else "未知任务"

    # 从 DB 字段获取状态
    progress = task.get("progress", 0) or 0
    current_stage = task.get("current_stage", "init")
    stage_detail = task.get("stage_detail", "")
    papers_fetched = task.get("papers_fetched", 0) or 0
    papers_new = task.get("papers_new", 0) or 0
    papers_selected = task.get("papers_selected", 0) or 0
    papers_analyzed = task.get("papers_analyzed", 0) or 0
    papers_failed = task.get("papers_failed", 0) or 0

    with st.container(border=True):
        # 标题行
        col1, col2 = st.columns([4, 1])
        with col1:
            st.markdown(f"**{job_name}**")
            running_time = _calculate_running_time(task.get("started_at"))
            st.caption(f"任务 ID: {task['id'][:8]}... | 运行时长: {running_time}")

        with col2:
            # 取消按钮（双路径：Executor 存活 vs DB 回退）
            if st.button("取消", key=f"cancel_running_{task['id']}", type="primary"):
                _cancel_task(task["id"], executor, queue)

        # 阶段和进度
        stage_display = _get_stage_display(current_stage)
        detail_str = f" ({stage_detail})" if stage_detail else ""
        st.caption(f"当前阶段: **{stage_display}**{detail_str}")

        # 进度条
        st.progress(min(progress / 100, 1.0))

        # 统计信息
        stats_parts = [f"抓取 {papers_fetched}"]
        if papers_new > 0:
            stats_parts.append(f"去重后 {papers_new}")
        if papers_selected > 0:
            stats_parts.append(f"粗排入选 {papers_selected}")
        if papers_analyzed > 0 or papers_failed > 0:
            stats_parts.append(f"已分析 {papers_analyzed}")
        if papers_failed > 0:
            stats_parts.append(f"失败 {papers_failed}")

        st.caption(" | ".join(stats_parts))

        # 日志展开按钮
        log_file = task.get("log_file")
        if log_file and Path(log_file).exists():
            with st.expander("查看日志"):
                content = _read_log_tail(log_file, max_lines=50)
                if content:
                    st.code(content, language="log", line_numbers=False)
                else:
                    st.info("日志为空")


def _render_pending_task_card(task: dict, queue, db) -> None:
    """渲染等待中任务卡片"""
    job = db.get_job(task["job_id"])
    job_name = job["name"] if job else "未知任务"

    col1, col2, col3 = st.columns([3, 2, 1])
    with col1:
        st.markdown(f"**{job_name}**")
        st.caption(f"ID: {task['id'][:8]}... | 触发: {task['trigger_type']}")

    with col2:
        st.caption(f"排队时间: {_utc_to_beijing(task['queued_at'])}")

    with col3:
        if st.button("取消", key=f"cancel_pending_{task['id']}"):
            if queue.cancel_task(task["id"]):
                st.success("已取消")
                st.rerun()


def _cancel_task(task_id: str, executor, queue) -> None:
    """取消任务（兼容 Executor 存活/不存活两种情况）"""
    # 检查 Executor 是否正在管理此任务
    if executor.is_running(task_id):
        # 路径 1：Executor 存活，物理杀死子进程
        if executor.cancel_current():
            st.success("任务已取消")
            st.rerun()
        else:
            st.error("取消失败")
    else:
        # 路径 2：Executor 不可用（服务重启后），直接更新 DB
        # 子进程会在下次 report() 时自检并退出
        if queue.cancel_running_task(task_id):
            st.success("取消信号已发送，任务将在下次检查点退出")
            st.rerun()
        else:
            st.error("取消失败")


def render_queue_page(services: dict[str, Any]) -> None:
    """渲染执行队列页面"""
    st.header("执行队列")

    queue = services["queue"]
    executor = services["executor"]
    db = services["db"]
    scheduler = services["scheduler"]

    # 运行中和等待中任务（使用 fragment 自动刷新）
    _render_running_tasks_fragment(queue, executor, db)

    # 即将执行的定时任务
    scheduled_jobs = scheduler.list_scheduled_jobs()
    if scheduled_jobs:
        st.subheader("定时任务")
        _render_scheduled_tasks(scheduled_jobs, db)
        st.divider()

    # 历史任务
    st.subheader("任务历史")

    # 筛选选项（放在 fragment 外，避免刷新时丢失状态）
    col1, col2 = st.columns([3, 1])
    with col1:
        status_filter = st.selectbox(
            "状态筛选",
            options=["全部", "completed", "failed", "cancelled"],
            index=0,
            label_visibility="collapsed",
            key="history_status_filter",
        )
    with col2:
        if st.button("刷新", use_container_width=True):
            st.rerun()

    # 历史任务列表（使用 fragment 自动刷新）
    _render_history_tasks_fragment(queue, db, status_filter)


def _render_scheduled_tasks(scheduled_jobs: list[dict], db) -> None:
    """渲染定时任务列表"""
    # 按下次执行时间排序
    sorted_jobs = sorted(
        [j for j in scheduled_jobs if j.get("next_run_time")],
        key=lambda x: x["next_run_time"],
    )

    if not sorted_jobs:
        st.info("暂无定时任务")
        return

    for sched in sorted_jobs:
        job = db.get_job(sched["id"])
        if not job:
            continue

        col1, col2, col3 = st.columns([3, 2, 1])
        with col1:
            st.markdown(f"**{job['name']}**")
            topic_display = (
                f"{job['topic'][:30]}..."
                if len(job.get("topic", "")) > 30
                else job.get("topic", "")
            )
            st.caption(f"主题: {topic_display}")
        with col2:
            next_run_local = _utc_to_beijing(sched["next_run_time"])
            st.caption(f"下次执行: {next_run_local}")
            cron_desc = _cron_to_description(job.get("cron", ""))
            st.caption(f"计划: {cron_desc}")
        with col3:
            st.caption("scheduled")


def _cron_to_description(cron: str) -> str:
    """将 cron 表达式转换为可读描述"""
    if not cron:
        return ""
    try:
        parts = cron.split()
        if len(parts) < 5:
            return cron

        minute, hour, _, _, weekday = parts

        # 时间
        time_str = f"{int(hour):02d}:{int(minute):02d}"

        # 星期
        weekday_map = {
            "*": "每天",
            "1-5": "工作日",
            "0": "周日",
            "1": "周一",
            "2": "周二",
            "3": "周三",
            "4": "周四",
            "5": "周五",
            "6": "周六",
        }
        weekday_str = weekday_map.get(weekday, weekday)

        return f"{weekday_str} {time_str}"
    except (ValueError, IndexError):
        return cron


def _render_history_task_card(task: dict, queue, db) -> None:
    """渲染历史任务卡片"""
    job = db.get_job(task["job_id"])
    job_name = job["name"] if job else "未知任务"

    status_icons = {
        "completed": "✅",
        "failed": "❌",
        "cancelled": "⚪",
    }
    status_icon = status_icons.get(task["status"], "❓")

    with st.container():
        col1, col2, col3 = st.columns([3, 2, 1])

        with col1:
            st.markdown(f"{status_icon} **{job_name}**")
            st.caption(f"ID: {task['id'][:8]}... | 触发: {task['trigger_type']}")

        with col2:
            # 完成时间
            st.caption(f"完成时间: {_utc_to_beijing(task.get('completed_at'))}")

            # 统计信息
            papers_fetched = task.get("papers_fetched", 0) or 0
            papers_new = task.get("papers_new", 0) or 0
            papers_analyzed = task.get("papers_analyzed", 0) or 0

            if papers_fetched > 0:
                st.caption(
                    f"论文: {papers_fetched} 获取, "
                    f"{papers_new} 新, "
                    f"{papers_analyzed} 分析"
                )

        with col3:
            # 查看日志按钮
            log_file = task.get("log_file")
            if log_file and Path(log_file).exists():
                if st.button("日志", key=f"log_{task['id']}", use_container_width=True):
                    st.session_state[f"show_log_{task['id']}"] = not st.session_state.get(
                        f"show_log_{task['id']}", False
                    )

        # 错误信息
        if task.get("error_message"):
            st.error(f"错误: {task['error_message']}")

        # 日志展开
        if st.session_state.get(f"show_log_{task['id']}"):
            log_file = task.get("log_file")
            if log_file and Path(log_file).exists():
                _render_log_viewer(log_file)

        st.divider()


def _render_log_viewer(log_file: str) -> None:
    """渲染日志查看器"""
    log_path = Path(log_file)
    if not log_path.exists():
        st.warning("日志文件不存在")
        return

    # 读取最后 200 行
    try:
        with open(log_path, errors="replace") as f:
            lines = deque(f, maxlen=200)
        content = "".join(lines)
        st.code(content, language="log")
    except Exception as e:
        st.error(f"读取日志失败: {e}")
