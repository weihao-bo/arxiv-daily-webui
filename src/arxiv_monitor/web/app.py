"""arXiv Monitor Web UI"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 加载 .env 文件（在启动前）
from dotenv import load_dotenv

# 查找项目根目录的 .env 文件
_env_file = Path(__file__).parent.parent.parent.parent / ".env"
if _env_file.exists():
    load_dotenv(_env_file)


def run_streamlit():
    """通过 streamlit run 启动应用"""
    from streamlit.web import cli as stcli

    # 获取当前文件路径
    app_path = Path(__file__).resolve()

    # 设置工作目录为项目根目录，确保能找到 .env
    project_root = app_path.parent.parent.parent.parent
    os.chdir(project_root)

    sys.argv = [
        "streamlit",
        "run",
        str(app_path),
        "--server.port=8907",
        "--server.address=0.0.0.0",
        "--server.headless=true",
    ]
    sys.exit(stcli.main())


def main():
    """Streamlit 应用主入口"""
    import streamlit as st

    from arxiv_monitor.web.services.singleton import get_services_cached

    # 页面配置
    st.set_page_config(
        page_title="arXiv Monitor",
        page_icon="📚",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    # 初始化服务（进程级单例）
    services = get_services_cached()

    # 侧边栏导航
    with st.sidebar:
        st.title("📚 arXiv Monitor")
        st.divider()

        page = st.radio(
            "导航",
            ["任务管理", "执行队列", "系统设置"],
            label_visibility="collapsed",
        )

        st.divider()

        # 服务状态
        st.caption("服务状态")
        executor = services["executor"]
        if executor.current_task:
            st.success("执行器: 运行中")
        else:
            st.info("执行器: 空闲")

        scheduler = services["scheduler"]
        scheduled_jobs = scheduler.list_scheduled_jobs()
        st.info(f"调度器: {len(scheduled_jobs)} 个定时任务")

    # 页面路由
    if page == "任务管理":
        from arxiv_monitor.web.views.jobs import render_jobs_page

        render_jobs_page(services)
    elif page == "执行队列":
        from arxiv_monitor.web.views.queue import render_queue_page

        render_queue_page(services)
    elif page == "系统设置":
        from arxiv_monitor.web.views.settings import render_settings_page

        render_settings_page(services)


if __name__ == "__main__":
    main()
