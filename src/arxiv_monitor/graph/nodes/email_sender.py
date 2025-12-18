"""邮件发送节点"""
from __future__ import annotations

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter
    from arxiv_monitor.graph.state import WorkflowState

logger = structlog.get_logger()


async def send_emails(
    state: WorkflowState,
    config: RunnableConfig,
) -> dict:
    """
    发送邮件报告

    使用 SMTP 发送 HTML 格式的报告邮件
    """
    configurable = config.get("configurable", {})
    cfg = configurable.get("cfg")
    reporter: ProgressReporter | None = configurable.get("reporter")

    # Phase 1: 上报进度
    if reporter:
        reporter.report(stage="notifying", progress=92, stage_detail="email")

    if cfg is None:
        # 不再从 config.yaml 回退加载，以 Web UI 配置为准
        logger.warning("未提供配置，跳过邮件发送")
        return {"emails_sent": []}

    # 检查是否启用邮件
    if not cfg.email.enabled:
        logger.info("邮件发送已禁用")
        return {"emails_sent": []}

    run_id = state.get("run_id")
    output_dir_str = configurable.get("output_dir", "./outputs") if configurable else "./outputs"
    output_dir = Path(output_dir_str)
    marker_path = output_dir / str(run_id) / "email_sent.flag" if run_id else None

    if marker_path and marker_path.exists() and not cfg.email.allow_resend:
        logger.info("检测到邮件已发送过，本次跳过", run_id=run_id)
        return {"emails_sent": []}

    # 检查是否有报告
    html_path = state.get("report_html_path")
    if not html_path:
        logger.info("没有报告，跳过邮件发送")
        return {"emails_sent": []}

    # 读取 HTML 报告
    html_content = Path(html_path).read_text(encoding="utf-8")

    # 获取 SMTP 密码
    smtp_password = os.environ.get("SMTP_PASSWORD", "")
    if not smtp_password:
        logger.warning("SMTP_PASSWORD 未设置，跳过邮件发送")
        return {"emails_sent": []}

    emails_sent = []
    topic = state["topic"]
    topic_intent = state.get("topic_intent")

    # 邮件标题：优先使用提取后的研究意图，否则使用原始主题
    if topic_intent and topic_intent.intent_description:
        # 截取意图描述的前 50 字符作为标题（避免过长）
        intent_short = topic_intent.intent_description[:50]
        if len(topic_intent.intent_description) > 50:
            intent_short += "..."
        email_subject = f"arXiv 论文监控报告 - {intent_short}"
    else:
        email_subject = f"arXiv 论文监控报告 - {topic}"

    # 创建邮件
    msg = MIMEMultipart("alternative")
    msg["Subject"] = email_subject
    msg["From"] = cfg.email.sender_email
    msg["To"] = ", ".join(cfg.email.recipients)

    # 添加 HTML 内容
    html_part = MIMEText(html_content, "html", "utf-8")
    msg.attach(html_part)

    def _send(port: int, use_ssl: bool) -> None:
        """
        发送邮件（尽量避免 quit/close 触发的假失败）

        部分 SMTP 服务器在邮件已接受后会主动断开连接，导致 smtplib 在退出时抛异常。
        这里将 quit/close 的异常吞掉，以避免误判失败并触发回退重发导致重复邮件。
        """
        server: smtplib.SMTP | smtplib.SMTP_SSL | None = None
        try:
            if use_ssl:
                server = smtplib.SMTP_SSL(cfg.email.smtp_server, port, timeout=30)
                server.ehlo()
                server.login(cfg.email.sender_email, smtp_password)
                server.send_message(msg)
            else:
                server = smtplib.SMTP(cfg.email.smtp_server, port, timeout=30)
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(cfg.email.sender_email, smtp_password)
                server.send_message(msg)
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:  # noqa: BLE001
                    try:
                        server.close()
                    except Exception:  # noqa: BLE001
                        pass

    sent = False
    primary_used = cfg.email.smtp_port
    try:
        # 主通道
        if primary_used == 465:
            _send(primary_used, use_ssl=True)
        else:
            _send(primary_used, use_ssl=False)
        sent = True
        logger.info("邮件发送成功", recipients=cfg.email.recipients, port=primary_used)
    except Exception as e:
        # 对 SSL(465) 场景：不自动回退，避免“其实已送达但异常触发重发”导致重复邮件
        if primary_used == 465:
            logger.warning("邮件发送出现异常(465)，未启用回退以避免重复发送", error=str(e))
        else:
            logger.warning("主通道发送失败，尝试 STARTTLS 587", error=str(e))
            try:
                _send(587, use_ssl=False)
                sent = True
                logger.info("邮件发送成功(回退通道)", recipients=cfg.email.recipients, port=587)
            except Exception as ee:
                logger.error("回退通道发送失败", error=str(ee))

    if sent and marker_path:
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        marker_path.write_text("sent", encoding="utf-8")
        emails_sent = cfg.email.recipients
    else:
        emails_sent = []

    return {"emails_sent": emails_sent}
