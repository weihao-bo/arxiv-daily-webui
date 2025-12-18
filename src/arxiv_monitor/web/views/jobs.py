"""任务管理页面"""
from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import streamlit as st
import yaml

# 北京时区 (UTC+8)
BEIJING_TZ = timezone(timedelta(hours=8))

# arXiv 分类列表
ARXIV_CATEGORIES = [
    ("cs.AI", "人工智能"),
    ("cs.CV", "计算机视觉"),
    ("cs.CL", "计算语言学"),
    ("cs.LG", "机器学习"),
]
DEFAULT_CATEGORIES = ["cs.AI", "cs.CV", "cs.CL", "cs.LG"]


@st.cache_data(ttl=60)
def _load_config_defaults() -> dict:
    """从 config.yaml 加载默认配置"""
    config_path = Path(__file__).parent.parent.parent.parent.parent / "config.yaml"
    if not config_path.exists():
        return {}

    try:
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        defaults = {}

        # 邮件配置
        email_config = config.get("email", {})
        if email_config.get("enabled"):
            defaults["email_enabled"] = True
            defaults["email_recipients"] = email_config.get("recipients", [])

        # 飞书配置
        lark_config = config.get("lark", {})
        if lark_config.get("enabled"):
            defaults["lark_enabled"] = True
            webhook_url = lark_config.get("webhook_url")
            if webhook_url:
                defaults["lark_webhook_urls"] = [webhook_url]

        return defaults
    except Exception:
        return {}


def _utc_to_beijing(utc_str: str | None) -> str:
    """将 UTC 时间字符串转换为北京时间显示"""
    if not utc_str:
        return ""
    try:
        if utc_str.endswith("Z"):
            utc_str = utc_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(utc_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        beijing_dt = dt.astimezone(BEIJING_TZ)
        return beijing_dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return utc_str[:16].replace("T", " ")


# arXiv 更新时间说明
ARXIV_UPDATE_INFO = """
**arXiv 更新时间说明：**

| 美东时间 | 北京时间 | 说明 |
|---------|---------|------|
| 周日 20:00 | 周一 09:00 | ✅ 有新论文公告 |
| 周一 20:00 | 周二 09:00 | ✅ 有新论文公告 |
| 周二 20:00 | 周三 09:00 | ✅ 有新论文公告 |
| 周三 20:00 | 周四 09:00 | ✅ 有新论文公告 |
| 周四 20:00 | 周五 09:00 | ✅ 有新论文公告 |
| 周五、周六 | 周六、周日 | ❌ 不公告新论文 |

**定时任务建议设置：**
- **执行时间**：北京时间 **13:00-14:00**（API 数据已更新）
- **执行日期**：**周一到周五**（工作日）
- **去重机制**：定时任务自动去重（避免重复分析），立即执行不去重

**立即执行说明：**
- 立即执行不去重，直接查询时间范围内的所有相关论文
- 周末执行「今天」模式时，会自动回退到最近工作日的论文
"""

# 时间范围选项说明
TIME_RANGE_OPTIONS = {
    "today": "今天（昨天至今）",
    "3days": "近 3 天",
    "week": "近 1 周",
}

TIME_RANGE_HELP = {
    "today": "查询昨天 00:00 UTC 至当前时刻的论文。推荐用于定时任务。",
    "3days": "查询 3 天前 00:00 UTC 至当前时刻的论文。",
    "week": "查询 7 天前 00:00 UTC 至当前时刻的论文。",
}


def render_jobs_page(services: dict[str, Any]) -> None:
    """渲染任务管理页面"""
    st.header("任务管理")

    db = services["db"]
    queue = services["queue"]
    scheduler = services["scheduler"]

    # 新建任务按钮
    col1, col2 = st.columns([6, 1])
    with col2:
        if st.button("+ 新建任务", use_container_width=True):
            st.session_state["show_job_form"] = True
            st.session_state["edit_job_id"] = None

    # 新建/编辑任务表单
    if st.session_state.get("show_job_form"):
        _render_job_form(db, scheduler, queue)

    st.divider()

    # 任务列表
    jobs = db.list_jobs()

    if not jobs:
        st.info("暂无任务，点击右上角创建一个")
        return

    for job in jobs:
        _render_job_card(job, db, queue, scheduler)


def _render_job_form(db, scheduler, queue) -> None:
    """
    渲染任务表单

    方案 A：使用动态 key 隔离不同 job 的表单状态
    - 每个字段的 key 格式为 f"{form_id}:{field_name}"
    - 切换 job 时 key 不同，Streamlit 会自动使用新的 value
    - 从机制上杜绝跨 job 串值
    """
    edit_job_id = st.session_state.get("edit_job_id")
    is_edit = edit_job_id is not None

    # 核心：form_id 用于隔离不同 job 的表单状态
    form_id = edit_job_id or "_new_"

    # 加载 config.yaml 中的默认配置
    config_defaults = _load_config_defaults()

    if is_edit:
        job = db.get_job(edit_job_id)
        if not job:
            st.error("任务不存在")
            return
        st.subheader(f"编辑任务: {job['name']}")
    else:
        # 新建任务时，将 config.yaml 的默认值合并到 job 中
        job = {
            "email_enabled": config_defaults.get("email_enabled", False),
            "email_recipients": json.dumps(config_defaults.get("email_recipients", [])),
            "lark_enabled": config_defaults.get("lark_enabled", False),
            "lark_webhook_urls": json.dumps(config_defaults.get("lark_webhook_urls", [])),
        }
        st.subheader("新建任务")

    # 定义所有字段的 key（使用 form_id 前缀）
    def k(field: str) -> str:
        """生成隔离的 key"""
        return f"{form_id}:{field}"

    # 初始化 checkbox 的 session state（只在 key 不存在时初始化）
    if k("email_checkbox") not in st.session_state:
        st.session_state[k("email_checkbox")] = bool(job.get("email_enabled", False))
    if k("lark_checkbox") not in st.session_state:
        st.session_state[k("lark_checkbox")] = bool(job.get("lark_enabled", False))
    if k("cron_checkbox") not in st.session_state:
        st.session_state[k("cron_checkbox")] = bool(job.get("cron_enabled", False))

    with st.container(border=True):
        # ===== 基础信息 =====
        st.markdown("**基础信息**")
        col1, col2 = st.columns(2)
        with col1:
            name = st.text_input(
                "任务名称",
                value=job.get("name", ""),
                placeholder="例如: AI Agent 每日监控",
                key=k("name"),
            )
        with col2:
            priority = st.slider(
                "优先级",
                min_value=1,
                max_value=10,
                value=job.get("priority", 5),
                help="1 最高，10 最低",
                key=k("priority"),
            )

        description = st.text_area(
            "描述",
            value=job.get("description", ""),
            placeholder="任务描述（可选）",
            height=68,
            key=k("description"),
        )

        # ===== 监控配置 =====
        st.markdown("**监控配置**")
        topic = st.text_input(
            "监控主题",
            value=job.get("topic", ""),
            placeholder="例如: agent memory, MLLM memory",
            key=k("topic"),
        )

        col1, col2 = st.columns(2)
        with col1:
            time_range_options = ["today", "3days", "week"]
            current_time_range = job.get("time_range", "today")
            if current_time_range not in time_range_options:
                current_time_range = "today"
            time_range = st.selectbox(
                "时间范围",
                options=time_range_options,
                index=time_range_options.index(current_time_range),
                format_func=lambda x: TIME_RANGE_OPTIONS.get(x, x),
                help=TIME_RANGE_HELP.get(current_time_range, ""),
                key=k("time_range"),
            )
            # 显示当前选项的详细说明
            if time_range != "today":
                st.caption(f"⚠️ {TIME_RANGE_HELP.get(time_range, '')}")
        with col2:
            analysis_mode_options = ["abstract_only", "with_pdf"]
            current_mode = job.get("analysis_mode", "abstract_only")
            if current_mode not in analysis_mode_options:
                current_mode = "abstract_only"
            analysis_mode = st.selectbox(
                "分析模式",
                options=analysis_mode_options,
                index=analysis_mode_options.index(current_mode),
                key=k("analysis_mode"),
            )

        # ===== arXiv 分类选择 =====
        st.markdown("**arXiv 分类**")
        categories_raw = job.get("arxiv_categories")
        if categories_raw:
            try:
                current_categories = json.loads(categories_raw)
            except json.JSONDecodeError:
                current_categories = DEFAULT_CATEGORIES
        else:
            current_categories = DEFAULT_CATEGORIES

        valid_options = [cat[0] for cat in ARXIV_CATEGORIES]
        current_categories = [c for c in current_categories if c in valid_options]
        if not current_categories:
            current_categories = DEFAULT_CATEGORIES

        selected_categories = st.multiselect(
            "选择要监控的 arXiv 分类",
            options=valid_options,
            default=current_categories,
            format_func=lambda x: next(
                (f"{cat[0]} ({cat[1]})" for cat in ARXIV_CATEGORIES if cat[0] == x),
                x
            ),
            help="所有时间范围都使用 Search API + submittedDate 查询",
            key=k("arxiv_categories"),
        )

        # ===== 高级选项 =====
        with st.expander("高级选项", expanded=False):
            col1, col2 = st.columns(2)
            with col1:
                force_reanalysis = st.checkbox(
                    "强制重新分析",
                    value=job.get("force_reanalysis", False),
                    help="忽略已分析的论文缓存，重新分析所有论文",
                    key=k("force_reanalysis"),
                )
            with col2:
                allow_resend = st.checkbox(
                    "允许重复发送通知",
                    value=job.get("allow_resend", False),
                    help="同一次运行允许重复发送邮件/飞书通知",
                    key=k("allow_resend"),
                )
            # 移除"强制发送报告"选项 - 每次执行都会生成报告

        # ===== 论文筛选与分析配置 =====
        st.markdown("**论文筛选配置（三阶段漏斗）**")
        st.caption("粗排(标题) → 摘要分析(标题+摘要) → PDF深度分析 → 报告推送")

        # 第一阶段：粗排
        st.markdown("**阶段1: 粗排（仅标题）**")
        col1, col2 = st.columns(2)
        with col1:
            st.slider(
                "粗排阈值 (1-5)",
                min_value=1,
                max_value=5,
                value=job.get("coarse_rank_threshold") or 2,
                help="基于标题快速筛选，低于此分数的论文将被过滤",
                key=k("coarse_rank_threshold"),
            )
        with col2:
            st.number_input(
                "粗排数量上限",
                min_value=1,
                max_value=200,
                value=job.get("coarse_rank_top_k") or 40,
                help="粗排后最多选多少篇进入摘要分析（同时满足阈值和数量限制）",
                key=k("coarse_rank_top_k"),
            )

        # 第二阶段：摘要分析
        st.markdown("**阶段2: 摘要分析（标题+摘要）**")
        col1, col2 = st.columns(2)
        with col1:
            st.slider(
                "摘要分析阈值 (1-5)",
                min_value=1,
                max_value=5,
                value=job.get("abstract_rank_threshold") or 3,
                help="基于标题和摘要重新评分，低于此分数的论文将被过滤",
                key=k("abstract_rank_threshold"),
            )
        with col2:
            st.number_input(
                "摘要分析数量上限",
                min_value=1,
                max_value=100,
                value=job.get("abstract_rank_top_k") or 20,
                help="摘要分析后最多选多少篇进入 PDF 深度分析（同时满足阈值和数量限制）",
                key=k("abstract_rank_top_k"),
            )

        st.caption("💡 阶段3（PDF深度分析）不再筛选，所有论文按最终评分排序推送报告")

        # ===== 通知配置 =====
        st.markdown("**通知配置**")

        col1, col2 = st.columns(2)
        with col1:
            st.checkbox(
                "启用邮件通知",
                key=k("email_checkbox"),
            )

        with col2:
            st.checkbox(
                "启用飞书通知",
                key=k("lark_checkbox"),
            )

        # 邮件配置详情
        if st.session_state.get(k("email_checkbox")):
            st.caption("收件人邮箱（每行一个）")
            existing_emails = json.loads(job.get("email_recipients") or "[]")
            email_recipients_str = st.text_area(
                "收件人邮箱列表",
                value="\n".join(existing_emails),
                placeholder="user1@example.com\nuser2@example.com",
                height=100,
                label_visibility="collapsed",
                key=k("email_recipients"),
            )
        else:
            email_recipients_str = ""

        # 飞书配置详情
        if st.session_state.get(k("lark_checkbox")):
            st.caption("飞书 Webhook URL（每行一个，支持多个群）")
            existing_webhooks = json.loads(job.get("lark_webhook_urls") or "[]")
            if not existing_webhooks and job.get("lark_webhook_url"):
                existing_webhooks = [job.get("lark_webhook_url")]
            lark_webhooks_str = st.text_area(
                "飞书 Webhook URL 列表",
                value="\n".join(existing_webhooks),
                placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxx",
                height=100,
                label_visibility="collapsed",
                key=k("lark_webhooks"),
            )
        else:
            lark_webhooks_str = ""

        st.divider()

        # ===== 定时配置 =====
        st.markdown("**定时配置**")

        st.info(ARXIV_UPDATE_INFO)

        st.checkbox(
            "启用定时执行",
            key=k("cron_checkbox"),
        )

        # 定时任务强制使用 today 模式
        if st.session_state.get(k("cron_checkbox")):
            if time_range != "today":
                st.warning(
                    "⚠️ 定时任务建议使用 `today` 模式（查询昨天至今的论文）。"
                    "保存时将自动设置为 `today`。"
                )

        if st.session_state.get(k("cron_checkbox")):
            col1, col2 = st.columns(2)
            with col1:
                existing_cron = job.get("cron") or "0 13 * * mon-fri"
                try:
                    parts = existing_cron.split()
                    hour = int(parts[1]) if len(parts) > 1 else 13
                    minute = int(parts[0]) if len(parts) > 0 else 0
                except (ValueError, IndexError):
                    hour, minute = 13, 0

                exec_time = st.time_input(
                    "执行时间",
                    value=time(hour, minute),
                    help="建议设置为 13:00-14:00（北京时间），此时 arXiv API 数据已更新",
                    key=k("exec_time"),
                )

            with col2:
                # APScheduler 使用 ISO 标准: 0=周一, 6=周日
                # 使用字符串格式更清晰
                weekday_options = {
                    "每天": "*",
                    "工作日 (周一至周五)": "mon-fri",
                    "周一": "mon",
                    "周二": "tue",
                    "周三": "wed",
                    "周四": "thu",
                    "周五": "fri",
                    "周六": "sat",
                    "周日": "sun",
                }
                try:
                    parts = existing_cron.split()
                    existing_weekday = parts[4] if len(parts) > 4 else "mon-fri"
                except (ValueError, IndexError):
                    existing_weekday = "mon-fri"

                weekday_labels = list(weekday_options.keys())
                weekday_values = list(weekday_options.values())
                try:
                    default_idx = weekday_values.index(existing_weekday)
                except ValueError:
                    default_idx = 1

                exec_weekday = st.selectbox(
                    "执行日期",
                    options=weekday_labels,
                    index=default_idx,
                    help="推荐选择「工作日」，因为 arXiv 周六周日不更新",
                    key=k("exec_weekday"),
                )
                # 周末警告
                if weekday_options[exec_weekday] in ["*", "sat", "sun"]:
                    st.warning("⚠️ arXiv 周六周日不更新新论文，建议选择「工作日」")

            weekday_value = weekday_options[exec_weekday]
            cron = f"{exec_time.minute} {exec_time.hour} * * {weekday_value}"
            st.caption(f"Cron 表达式: `{cron}` (时区: Asia/Shanghai)")
        else:
            cron = None

        st.divider()

        # ===== 提交按钮 =====
        col1, col2, col3 = st.columns(3)
        with col1:
            submitted = st.button(
                "保存" if is_edit else "创建",
                use_container_width=True,
                type="primary",
                key=k("submit"),
            )
        with col2:
            run_now = st.button(
                "保存并立即执行",
                use_container_width=True,
                key=k("run_now"),
            )
        with col3:
            cancelled = st.button("取消", use_container_width=True, key=k("cancel"))

        if cancelled:
            _clear_form_state(form_id)
            st.rerun()

        if submitted or run_now:
            if not name or not topic:
                st.error("任务名称和监控主题不能为空")
                return

            # 解析收件人列表
            email_recipients = [
                e.strip()
                for e in email_recipients_str.split("\n")
                if e.strip() and "@" in e
            ]

            # 解析飞书 webhook 列表
            lark_webhooks = [
                w.strip()
                for w in lark_webhooks_str.split("\n")
                if w.strip() and w.strip().startswith("http")
            ]

            # 定时任务强制使用 today 模式（RSS 精准获取）
            cron_enabled = st.session_state.get(k("cron_checkbox"), False)
            final_time_range = "today" if cron_enabled else time_range

            job_data = {
                "name": name,
                "description": description,
                "priority": priority,
                "topic": topic,
                "time_range": final_time_range,
                "analysis_mode": analysis_mode,
                "arxiv_categories": json.dumps(selected_categories),
                "force_reanalysis": force_reanalysis,
                "allow_resend": allow_resend,
                # 阶段1: 粗排配置（仅标题）
                "coarse_rank_threshold": st.session_state.get(k("coarse_rank_threshold"), 2),
                "coarse_rank_top_k": st.session_state.get(k("coarse_rank_top_k"), 40),
                # 阶段2: 摘要分析配置（标题+摘要）
                "abstract_rank_threshold": st.session_state.get(k("abstract_rank_threshold"), 3),
                "abstract_rank_top_k": st.session_state.get(k("abstract_rank_top_k"), 20),
                # 通知配置
                "email_enabled": st.session_state.get(k("email_checkbox"), False),
                "email_recipients": json.dumps(email_recipients),
                "lark_enabled": st.session_state.get(k("lark_checkbox"), False),
                "lark_webhook_url": lark_webhooks[0] if lark_webhooks else "",
                "lark_webhook_urls": json.dumps(lark_webhooks),
                "cron": cron,
                "cron_enabled": st.session_state.get(k("cron_checkbox"), False),
                "cron_timezone": "Asia/Shanghai",
            }

            try:
                if is_edit:
                    db.update_job(edit_job_id, **job_data)
                    job_data["id"] = edit_job_id
                    scheduler.update_job(job_data)
                    st.success("任务已更新")
                    job_id = edit_job_id
                else:
                    job_id = db.create_job(**job_data)
                    if st.session_state.get(k("cron_checkbox")) and cron:
                        job_data["id"] = job_id
                        scheduler.update_job(job_data)
                    st.success("任务已创建")

                if run_now:
                    task_id = queue.enqueue(job_id, priority, "manual")
                    st.success(f"已加入执行队列: {task_id[:8]}...")

                _clear_form_state(form_id)
                st.rerun()
            except Exception as e:
                st.error(f"保存失败: {e}")


def _clear_form_state(form_id: str | None = None):
    """
    清除表单相关的 session state

    Args:
        form_id: 如果提供，清除该 form_id 的所有字段；否则只清除基础状态
    """
    st.session_state["show_job_form"] = False
    st.session_state["edit_job_id"] = None

    if form_id:
        # 清除该 form_id 的所有字段
        keys_to_delete = [k for k in st.session_state.keys() if k.startswith(f"{form_id}:")]
        for key in keys_to_delete:
            del st.session_state[key]


def _render_job_card(job: dict, db, queue, scheduler) -> None:
    """渲染任务卡片"""
    with st.container():
        col1, col2 = st.columns([5, 2])

        with col1:
            if job.get("last_run_status") == "completed":
                status_icon = "🟢"
            elif job.get("last_run_status") == "failed":
                status_icon = "🔴"
            else:
                status_icon = "⚪"

            st.markdown(f"### {status_icon} {job['name']}")
            st.caption(f"主题: {job['topic']}")

            notifications = []
            if job.get("email_enabled"):
                recipients = json.loads(job.get("email_recipients") or "[]")
                notifications.append(f"邮件({len(recipients)}个)")
            if job.get("lark_enabled"):
                webhooks = json.loads(job.get("lark_webhook_urls") or "[]")
                if not webhooks and job.get("lark_webhook_url"):
                    webhooks = [job.get("lark_webhook_url")]
                notifications.append(f"飞书({len(webhooks)}个)")
            if notifications:
                st.caption(f"通知: {', '.join(notifications)}")

            if job.get("cron_enabled") and job.get("cron"):
                next_run = scheduler.get_next_run_time(job["id"])
                cron_desc = _cron_to_description(job["cron"])
                if next_run:
                    next_run_local = _utc_to_beijing(next_run)
                    st.caption(f"定时: {cron_desc} | 下次: {next_run_local}")
                else:
                    st.caption(f"定时: {cron_desc}")
            else:
                st.caption("定时: 未设置")

            if job.get("last_run_at"):
                last_run = _utc_to_beijing(job["last_run_at"])
                status = job.get("last_run_status", "unknown")
                st.caption(f"上次运行: {last_run} ({status})")

                if status == "failed":
                    recent_tasks = queue.list_tasks(job_id=job["id"], limit=1)
                    if recent_tasks and recent_tasks[0].get("error_message"):
                        st.error(f"失败原因: {recent_tasks[0]['error_message']}")

        with col2:
            btn_col1, btn_col2 = st.columns(2)
            with btn_col1:
                if st.button(
                    "▶️ 运行", key=f"run_{job['id']}", use_container_width=True
                ):
                    task_id = queue.enqueue(job["id"], job["priority"], "manual")
                    st.success(f"已加入队列: {task_id[:8]}...")
                    st.rerun()

            with btn_col2:
                if st.button(
                    "✏️ 编辑", key=f"edit_{job['id']}", use_container_width=True
                ):
                    st.session_state["show_job_form"] = True
                    st.session_state["edit_job_id"] = job["id"]
                    st.rerun()

            btn_col3, btn_col4 = st.columns(2)
            with btn_col3:
                recent_tasks = queue.list_tasks(job_id=job["id"], limit=1)
                if recent_tasks and recent_tasks[0].get("log_file"):
                    if st.button(
                        "📋 日志", key=f"log_{job['id']}", use_container_width=True
                    ):
                        st.session_state[f"show_log_{job['id']}"] = not st.session_state.get(
                            f"show_log_{job['id']}", False
                        )

            with btn_col4:
                if st.button(
                    "🗑️ 删除", key=f"del_{job['id']}", use_container_width=True
                ):
                    st.session_state[f"confirm_delete_{job['id']}"] = True

        if st.session_state.get(f"confirm_delete_{job['id']}"):
            st.warning(f"确定要删除任务 '{job['name']}' 吗？")
            col1, col2 = st.columns(2)
            with col1:
                if st.button("确认删除", key=f"confirm_{job['id']}", type="primary"):
                    scheduler.remove_job(job["id"])
                    db.delete_job(job["id"])
                    st.session_state[f"confirm_delete_{job['id']}"] = False
                    st.success("任务已删除")
                    st.rerun()
            with col2:
                if st.button("取消", key=f"cancel_{job['id']}"):
                    st.session_state[f"confirm_delete_{job['id']}"] = False
                    st.rerun()

        if st.session_state.get(f"show_log_{job['id']}"):
            recent_tasks = queue.list_tasks(job_id=job["id"], limit=1)
            if recent_tasks and recent_tasks[0].get("log_file"):
                _render_log_viewer(recent_tasks[0]["log_file"])

        _render_job_queue(job, queue, scheduler)

        st.divider()


def _render_log_viewer(log_file: str) -> None:
    """渲染日志查看器"""
    from collections import deque
    from pathlib import Path

    log_path = Path(log_file)
    if not log_path.exists():
        st.warning("日志文件不存在")
        return

    try:
        with open(log_path, errors="replace") as f:
            lines = deque(f, maxlen=100)
        content = "".join(lines)
        st.code(content, language="log")
    except Exception as e:
        st.error(f"读取日志失败: {e}")


def _cron_to_description(cron: str) -> str:
    """将 cron 表达式转换为可读描述"""
    try:
        parts = cron.split()
        if len(parts) < 5:
            return cron

        minute, hour, _, _, weekday = parts
        time_str = f"{int(hour):02d}:{int(minute):02d}"

        # 支持字符串格式（新）和数字格式（旧，兼容）
        weekday_map = {
            # 字符串格式（新）
            "*": "每天",
            "mon-fri": "工作日",
            "sun-thu": "工作日(UTC)",  # 时区转换后的结果
            "mon": "周一",
            "tue": "周二",
            "wed": "周三",
            "thu": "周四",
            "fri": "周五",
            "sat": "周六",
            "sun": "周日",
            # 数字格式（旧，兼容）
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


def _render_job_queue(job: dict, queue, scheduler) -> None:
    """渲染任务的执行队列（pending 和 running 状态）"""
    running_tasks = queue.list_tasks(job_id=job["id"], status="running", limit=5)
    pending_tasks = queue.list_tasks(job_id=job["id"], status="pending", limit=5)
    active_tasks = running_tasks + pending_tasks

    next_run = None
    if job.get("cron_enabled") and job.get("cron"):
        next_run = scheduler.get_next_run_time(job["id"])

    if not active_tasks and not next_run:
        return

    with st.expander("执行队列", expanded=len(running_tasks) > 0):
        for task in running_tasks:
            col1, col2 = st.columns([4, 1])
            with col1:
                st.markdown(f"🔄 **运行中** - {task['id'][:8]}...")
                st.caption(f"开始时间: {_utc_to_beijing(task.get('started_at'))}")
            with col2:
                st.caption(task["trigger_type"])

        for task in pending_tasks:
            col1, col2 = st.columns([4, 1])
            with col1:
                st.markdown(f"🕐 **等待中** - {task['id'][:8]}...")
                st.caption(f"排队时间: {_utc_to_beijing(task.get('queued_at'))}")
            with col2:
                st.caption(task["trigger_type"])

        if next_run:
            col1, col2 = st.columns([4, 1])
            with col1:
                st.markdown("⏰ **定时待执行**")
                st.caption(f"下次执行: {_utc_to_beijing(next_run)}")
            with col2:
                st.caption("scheduled")
