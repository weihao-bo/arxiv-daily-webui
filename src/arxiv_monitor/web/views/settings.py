"""系统设置页面"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import streamlit as st
import yaml

# 北京时区 (UTC+8)
BEIJING_TZ = timezone(timedelta(hours=8))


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


def render_settings_page(services: dict[str, Any]) -> None:
    """渲染系统设置页面"""
    st.header("系统设置")

    db = services["db"]

    # 首次加载时从 config.yaml 初始化配置
    _init_settings_from_config(db)

    tab1, tab2, tab3 = st.tabs(["LLM 配置", "邮件配置", "服务状态"])

    with tab1:
        _render_llm_settings(db)

    with tab2:
        _render_email_settings(db)

    with tab3:
        _render_service_status(services)


def _init_settings_from_config(db) -> None:
    """从 config.yaml 初始化全局配置（仅首次）"""
    # 检查是否已初始化
    if db.get_global_setting("_initialized_from_config"):
        return

    config_path = Path("config.yaml")
    if not config_path.exists():
        return

    try:
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f)
    except Exception:
        return

    # 初始化 providers
    if "providers" in config:
        db.set_global_setting("providers", json.dumps(config["providers"]))

    # 初始化 llm
    if "llm" in config:
        db.set_global_setting("llm", json.dumps(config["llm"]))

    # 初始化 email
    if "email" in config:
        email_config = {
            "smtp_server": config["email"].get("smtp_server", "smtp.qq.com"),
            "smtp_port": config["email"].get("smtp_port", 465),
            "sender_email": config["email"].get("sender_email", ""),
        }
        db.set_global_setting("email", json.dumps(email_config))

    # 初始化 arxiv
    if "arxiv" in config:
        db.set_global_setting("arxiv", json.dumps(config["arxiv"]))

    # 标记已初始化
    db.set_global_setting("_initialized_from_config", "true")


def _render_llm_settings(db) -> None:
    """渲染 LLM 配置"""
    st.subheader("LLM 服务配置")

    # 获取当前设置
    providers_str = db.get_global_setting("providers") or "{}"
    llm_str = db.get_global_setting("llm") or "{}"

    providers = json.loads(providers_str)
    llm = json.loads(llm_str)

    # 显示环境变量状态 - 动态获取配置的 api_key_env
    st.markdown("**环境变量状态**")
    if providers:
        for name, provider_data in providers.items():
            api_key_env = provider_data.get("api_key_env", "")
            if api_key_env:
                _show_env_status(api_key_env, f"{name} API Key")
    else:
        st.info("尚未配置 LLM Provider")

    st.divider()

    with st.form("llm_settings"):
        st.markdown("**Provider 配置**")
        st.caption("配置 LLM 服务提供商（一般无需修改，从 config.yaml 自动加载）")

        # 简单的 provider 配置
        provider_name = st.text_input(
            "Provider 名称",
            value=list(providers.keys())[0] if providers else "",
            placeholder="custom",
        )

        provider_data = providers.get(provider_name, {})

        col1, col2 = st.columns(2)
        with col1:
            base_url = st.text_input(
                "Base URL",
                value=provider_data.get("base_url", ""),
                placeholder="https://api.example.com/v1",
            )
        with col2:
            api_key_env = st.text_input(
                "API Key 环境变量名",
                value=provider_data.get("api_key_env", ""),
                placeholder="CUSTOM_API_KEY",
                help="引用 .env 文件中的环境变量名",
            )

        st.divider()

        st.markdown("**模型配置**")

        col1, col2 = st.columns(2)
        with col1:
            keyword_model = st.text_input(
                "关键词生成模型",
                value=llm.get("keyword_model", ""),
                placeholder="custom:model-name",
                help="格式: provider:model_name",
            )
        with col2:
            analysis_model = st.text_input(
                "论文分析模型",
                value=llm.get("analysis_model", ""),
                placeholder="custom:model-name",
            )

        col1, col2 = st.columns(2)
        with col1:
            temperature = st.slider(
                "Temperature",
                min_value=0.0,
                max_value=1.0,
                value=float(llm.get("temperature", 0.3)),
                step=0.1,
            )
        with col2:
            max_concurrent = st.number_input(
                "最大并发数",
                min_value=1,
                max_value=20,
                value=int(llm.get("max_concurrent", 5)),
            )

        if st.form_submit_button("保存", use_container_width=True, type="primary"):
            # 更新 providers
            new_providers = {
                provider_name: {
                    "type": "openai_compatible",
                    "base_url": base_url,
                    "api_key_env": api_key_env,
                }
            }

            # 更新 llm
            new_llm = {
                "keyword_model": keyword_model,
                "analysis_model": analysis_model,
                "temperature": temperature,
                "max_concurrent": max_concurrent,
            }

            db.set_global_setting("providers", json.dumps(new_providers))
            db.set_global_setting("llm", json.dumps(new_llm))

            st.success("配置已保存")
            st.rerun()


def _render_email_settings(db) -> None:
    """渲染邮件配置"""
    st.subheader("邮件服务配置")

    # 显示环境变量状态
    st.markdown("**环境变量状态**")
    _show_env_status("SMTP_PASSWORD", "SMTP 密码")

    st.divider()

    email_str = db.get_global_setting("email") or "{}"
    email = json.loads(email_str)

    with st.form("email_settings"):
        col1, col2 = st.columns(2)
        with col1:
            smtp_server = st.text_input(
                "SMTP 服务器",
                value=email.get("smtp_server", "smtp.qq.com"),
            )
        with col2:
            smtp_port = st.number_input(
                "端口",
                min_value=1,
                max_value=65535,
                value=int(email.get("smtp_port", 465)),
            )

        sender_email = st.text_input(
            "发件人邮箱",
            value=email.get("sender_email", ""),
        )

        st.caption("💡 SMTP 密码从 .env 文件的 SMTP_PASSWORD 环境变量读取，无需在此配置")

        if st.form_submit_button("保存", use_container_width=True, type="primary"):
            new_email = {
                "smtp_server": smtp_server,
                "smtp_port": smtp_port,
                "sender_email": sender_email,
            }
            db.set_global_setting("email", json.dumps(new_email))
            st.success("配置已保存")


def _show_env_status(env_name: str, label: str) -> None:
    """显示环境变量状态（遮挡显示）"""
    value = os.environ.get(env_name)
    if value:
        # 遮挡显示：只显示前4位和后4位
        if len(value) > 10:
            masked = value[:4] + "*" * (len(value) - 8) + value[-4:]
        else:
            masked = "*" * len(value)
        st.success(f"✅ {label} ({env_name}): `{masked}`")
    else:
        st.error(f"❌ {label} ({env_name}): 未设置，请在 .env 文件中配置")


def _render_service_status(services) -> None:
    """渲染服务状态"""
    st.subheader("服务状态")

    executor = services["executor"]
    scheduler = services["scheduler"]
    watchdog = services["watchdog"]

    # 执行器状态
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**任务执行器**")
        if executor.current_task:
            st.success("运行中")
            st.caption(f"当前任务: {executor.current_task['id'][:8]}...")
        else:
            st.info("空闲")

    with col2:
        st.markdown("**看门狗**")
        timeout_minutes = watchdog.HEARTBEAT_TIMEOUT_SECONDS // 60
        st.info(f"超时阈值: {timeout_minutes} 分钟")
        st.caption(f"检查间隔: {watchdog.CHECK_INTERVAL} 秒")

    st.divider()

    # 调度器状态
    st.markdown("**定时调度器**")
    scheduled_jobs = scheduler.list_scheduled_jobs()
    if scheduled_jobs:
        for sj in scheduled_jobs:
            job = services["db"].get_job(sj["id"])
            job_name = job["name"] if job else "未知"
            next_run = _utc_to_beijing(sj.get("next_run_time"))
            st.caption(f"- {job_name}: 下次运行 {next_run}")
    else:
        st.info("暂无定时任务")

    st.divider()

    # 数据管理
    st.markdown("**数据管理**")

    db_path = Path("./data/monitor.db")
    logs_dir = Path("./logs")
    pdf_cache = Path("./data/pdf_cache")

    col1, col2, col3 = st.columns(3)
    with col1:
        if db_path.exists():
            size_mb = db_path.stat().st_size / (1024 * 1024)
            st.metric("数据库", f"{size_mb:.1f} MB")
        else:
            st.metric("数据库", "不存在")

    with col2:
        if logs_dir.exists():
            log_files = list(logs_dir.glob("*.log"))
            total_size = sum(f.stat().st_size for f in log_files)
            size_mb = total_size / (1024 * 1024)
            st.metric("日志", f"{size_mb:.1f} MB ({len(log_files)} 个)")
        else:
            st.metric("日志", "0 个")

    with col3:
        if pdf_cache.exists():
            pdf_files = list(pdf_cache.glob("*.pdf"))
            total_size = sum(f.stat().st_size for f in pdf_files)
            size_mb = total_size / (1024 * 1024)
            st.metric("PDF 缓存", f"{size_mb:.1f} MB ({len(pdf_files)} 个)")
        else:
            st.metric("PDF 缓存", "0 个")

    # 清理按钮
    col1, col2 = st.columns(2)
    with col1:
        if st.button("清理 7 天前日志", use_container_width=True):
            _cleanup_old_logs(7)
            st.success("日志已清理")
    with col2:
        if st.button("清理 30 天前缓存", use_container_width=True):
            _cleanup_old_cache(30)
            st.success("缓存已清理")


def _cleanup_old_logs(days: int) -> None:
    """清理旧日志"""
    import time

    logs_dir = Path("./logs")
    if not logs_dir.exists():
        return

    cutoff = time.time() - days * 24 * 60 * 60
    for log_file in logs_dir.glob("*.log"):
        if log_file.stat().st_mtime < cutoff:
            log_file.unlink()


def _cleanup_old_cache(days: int) -> None:
    """清理旧缓存"""
    import time

    cache_dir = Path("./data/pdf_cache")
    if not cache_dir.exists():
        return

    cutoff = time.time() - days * 24 * 60 * 60
    for cache_file in cache_dir.glob("*.pdf"):
        if cache_file.stat().st_mtime < cutoff:
            cache_file.unlink()
