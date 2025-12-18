"""Lark 机器人推送节点"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import structlog
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter
    from arxiv_monitor.graph.state import WorkflowState

logger = structlog.get_logger()


async def send_lark_notification(
    state: WorkflowState,
    config: RunnableConfig,
) -> dict:
    """
    通过 Lark 自定义机器人 Webhook 推送报告

    使用交互式卡片：
    - 顶部显示统计摘要
    - 入选论文列表（有序列表：标题链接 + 一句话总结）
    - 折叠面板内显示论文详细分析（不重复摘要和列表内容）
    """
    configurable = config.get("configurable", {})
    cfg = configurable.get("cfg")
    reporter: ProgressReporter | None = configurable.get("reporter")

    # Phase 1: 上报进度
    if reporter:
        reporter.report(stage="notifying", progress=96, stage_detail="lark")

    if cfg is None:
        # 不再从 config.yaml 回退加载，以 Web UI 配置为准
        logger.warning("未提供配置，跳过 Lark 推送")
        return {"lark_sent": False, "lark_error": "missing_config"}

    if not cfg.lark.enabled:
        logger.info("Lark 推送已禁用")
        return {"lark_sent": False, "lark_error": None}

    # 检查是否已发送过
    run_id = state.get("run_id")
    output_dir_str = configurable.get("output_dir", "./outputs")
    output_dir = Path(output_dir_str)
    marker_path = output_dir / str(run_id) / "lark_sent.flag" if run_id else None

    if marker_path and marker_path.exists() and not cfg.lark.allow_resend:
        logger.info("检测到 Lark 已推送过，本次跳过", run_id=run_id)
        return {"lark_sent": False, "lark_error": None}

    report_path = state.get("report_md_path") or state.get("report_html_path")
    if not report_path:
        logger.info("没有报告，跳过 Lark 推送")
        return {"lark_sent": False, "lark_error": "no_report"}

    try:
        content = Path(report_path).read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        logger.error("读取报告失败", error=str(e))
        return {"lark_sent": False, "lark_error": f"read_error:{e}"}

    # 如果只有 HTML，转为 Markdown
    if report_path.endswith(".html"):
        content = _html_to_markdown(content)

    # 解析报告内容
    parsed = _parse_report(content)

    # 标题：优先使用提取后的研究意图
    topic_intent = state.get("topic_intent")
    if topic_intent and topic_intent.intent_description:
        # 截取意图描述的前 30 字符（飞书标题不宜过长）
        intent_short = topic_intent.intent_description[:30]
        if len(topic_intent.intent_description) > 30:
            intent_short += "..."
        title = f"📚 arXiv 论文监控报告 - {intent_short}"
    else:
        title = f"📚 arXiv 论文监控报告 - {state.get('topic', '')}"

    # 构建摘要部分
    summary_parts = [
        f"**🆔 run_id:** `{state.get('run_id', '')}`",
        f"**🕐 时间范围:** {state.get('time_range', '')}",
    ]

    if parsed["stats"]:
        summary_parts.append("")
        summary_parts.append("**📊 统计摘要**")
        for stat in parsed["stats"]:
            summary_parts.append(f"• {stat}")

    summary_md = "\n".join(summary_parts)

    # 构建论文列表（有序列表：标题链接 + 一句话总结）
    paper_list_parts = []
    if parsed["papers"]:
        paper_list_parts.append("**📋 入选论文一览**")
        paper_list_parts.append("")
        for idx, paper in enumerate(parsed["papers"], 1):
            title_text = paper["title"]
            url = paper["url"]
            highlight = paper["highlight"]

            # 格式：序号. [标题](链接)
            #       一句话亮点
            if url:
                paper_list_parts.append(f"**{idx}.** [{title_text}]({url})")
            else:
                paper_list_parts.append(f"**{idx}.** {title_text}")

            if highlight:
                paper_list_parts.append(f"   {highlight}")
            paper_list_parts.append("")

    paper_list_md = "\n".join(paper_list_parts)

    # 详情部分：只保留"## 论文分析"之后的内容，不重复摘要和表格
    detail_md = parsed["detail_content"]
    if not detail_md:
        detail_md = content  # 回退

    detail_md = _sanitize_markdown_for_lark(detail_md)

    # 按长度分块
    max_chars = cfg.lark.max_chars
    if max_chars and max_chars > 0 and len(detail_md) > max_chars:
        detail_md = detail_md[:max_chars] + "\n\n(内容因长度被截断)"

    detail_chunks = _chunk_markdown(detail_md, chunk_size=3500)
    detail_elements = [{"tag": "markdown", "content": ch} for ch in detail_chunks]

    # 构建卡片
    card = {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": title}},
        "body": {
            "elements": [
                {"tag": "markdown", "content": summary_md},
                {"tag": "hr"},
                {"tag": "markdown", "content": paper_list_md},
                {"tag": "hr"},
                {
                    "tag": "collapsible_panel",
                    "expanded": False,
                    "header": {
                        "title": {"tag": "plain_text", "content": "📖 点击展开查看论文详细分析"}
                    },
                    "elements": detail_elements,
                },
            ],
        },
    }

    payload = {
        "msg_type": "interactive",
        "card": card,
    }

    # 支持多个 webhook
    webhook_urls = cfg.lark.webhook_urls or []
    if not webhook_urls and cfg.lark.webhook_url:
        webhook_urls = [cfg.lark.webhook_url]

    if not webhook_urls:
        logger.warning("没有配置飞书 webhook")
        return {"lark_sent": False, "lark_error": "no_webhook_url"}

    success_count = 0
    errors = []

    async with httpx.AsyncClient(timeout=30) as client:
        for webhook_url in webhook_urls:
            try:
                resp = await client.post(webhook_url, json=payload)
                try:
                    resp_json = resp.json()
                except Exception:  # noqa: BLE001
                    resp_json = {}

                if resp.status_code < 300 and resp_json.get("code", 0) == 0:
                    run_id = state.get("run_id")
                    logger.info("Lark 推送成功", webhook=webhook_url[:50], run_id=run_id)
                    success_count += 1
                else:
                    error_detail = f"status={resp.status_code}, body={resp.text[:100]}"
                    logger.error("Lark 推送失败", webhook=webhook_url[:50], detail=error_detail)
                    errors.append(f"{webhook_url[:30]}...:{error_detail}")
            except Exception as e:  # noqa: BLE001
                logger.error("Lark 推送请求失败", webhook=webhook_url[:50], error=str(e))
                errors.append(f"{webhook_url[:30]}...:{e}")

    if success_count > 0:
        logger.info(f"Lark 推送完成: {success_count}/{len(webhook_urls)} 成功")
        # 写入标记文件，防止重复发送
        if marker_path:
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text("sent", encoding="utf-8")
        return {"lark_sent": True, "lark_error": "; ".join(errors) if errors else None}

    return {"lark_sent": False, "lark_error": "; ".join(errors)}


def _parse_report(content: str) -> dict:
    """
    解析报告内容，提取：
    - stats: 统计摘要列表
    - papers: [{title, url, highlight}, ...]
    - detail_content: 论文详细分析部分（不含摘要和表格）
    """
    result = {
        "stats": [],
        "papers": [],
        "detail_content": "",
    }

    lines = content.split("\n")

    # 1. 提取统计摘要
    in_stats = False
    for line in lines:
        if "## 统计摘要" in line:
            in_stats = True
            continue
        if in_stats:
            if line.startswith("##"):
                break
            if line.strip().startswith("-"):
                result["stats"].append(line.strip().lstrip("- "))

    # 2. 从表格或论文标题中提取论文列表
    # 优先从表格提取（包含一句话亮点）
    table_pattern = re.compile(
        r"\|\s*\[([^\]]+)\]\(([^)]+)\)\s*\|\s*(\d/\d)\s*\|\s*([^|]+)\s*\|"
    )
    for match in table_pattern.finditer(content):
        title = match.group(1).strip()
        url = match.group(2).strip()
        # relevance = match.group(3).strip()
        highlight = match.group(4).strip()

        # 将锚点链接转换为 arXiv 地址（飞书不支持页内跳转）
        if url.startswith("#paper-"):
            arxiv_id = url.replace("#paper-", "")
            url = f"https://arxiv.org/abs/{arxiv_id}"

        result["papers"].append({
            "title": title,
            "url": url,
            "highlight": highlight,
        })

    # 如果表格解析失败，从 ### 标题提取
    if not result["papers"]:
        paper_heading = re.compile(r"^###\s*\[([^\]]+)\]\((https?://[^\)]+)\)")
        highlight_pattern = re.compile(r"\*\*一句话亮点\*\*[：:]\s*(.+)")

        current_paper = None
        for line in lines:
            m = paper_heading.match(line.strip())
            if m:
                if current_paper:
                    result["papers"].append(current_paper)
                current_paper = {
                    "title": m.group(1),
                    "url": m.group(2),
                    "highlight": "",
                }
            elif current_paper:
                hm = highlight_pattern.search(line)
                if hm and not current_paper["highlight"]:
                    current_paper["highlight"] = hm.group(1).strip()

        if current_paper:
            result["papers"].append(current_paper)

    # 3. 提取论文详细分析部分（从"## 论文分析"开始，不含之前的内容）
    detail_start = content.find("## 论文分析")
    if detail_start != -1:
        result["detail_content"] = content[detail_start:]
    else:
        # 回退：从第一个 ### 开始
        first_paper = content.find("###")
        if first_paper != -1:
            result["detail_content"] = content[first_paper:]

    return result


def _html_to_markdown(html: str) -> str:
    """简易 HTML -> Markdown 转换"""
    text = html
    # 移除脚本/样式
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", text)
    # 链接
    text = re.sub(r'(?is)<a\s+href="([^"]+)"[^>]*>(.*?)</a>', r"[\2](\1)", text)
    # 标题
    for level in range(6, 0, -1):
        text = re.sub(
            rf"(?is)<h{level}[^>]*>(.*?)</h{level}>",
            "\n" + "#" * level + r" \1\n",
            text,
        )
    # 粗体/斜体
    text = re.sub(r"(?is)<strong[^>]*>(.*?)</strong>", r"**\1**", text)
    text = re.sub(r"(?is)<b[^>]*>(.*?)</b>", r"**\1**", text)
    text = re.sub(r"(?is)<em[^>]*>(.*?)</em>", r"*\1*", text)
    text = re.sub(r"(?is)<i[^>]*>(.*?)</i>", r"*\1*", text)
    # 列表项
    text = re.sub(r"(?is)<li[^>]*>\s*(.*?)\s*</li>", r"- \1\n", text)
    text = re.sub(r"(?is)</(ul|ol)>", "\n", text)
    # 换行/段落
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</p>", "\n\n", text)
    # 剩余标签去掉
    text = re.sub(r"(?s)<[^>]+>", "", text)
    # 压缩空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _chunk_markdown(md: str, chunk_size: int) -> list[str]:
    """按段落切分，避免切断链接"""
    if len(md) <= chunk_size:
        return [md]

    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0

    for para in md.split("\n\n"):
        p = para.strip()
        if not p:
            continue
        add_len = len(p) + 2
        if buf_len + add_len > chunk_size and buf:
            chunks.append("\n\n".join(buf))
            buf = [p]
            buf_len = len(p)
        else:
            buf.append(p)
            buf_len += add_len

    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def _sanitize_markdown_for_lark(md: str) -> str:
    """
    清理 Markdown，适配 Lark 卡片渲染：
    - 带链接的标题 -> 加粗链接
    - 表格 -> 移除（已在摘要中展示）
    """
    lines = md.splitlines()

    # 1) 标题链接：### [Title](url) -> **[Title](url)**
    out: list[str] = []
    heading_link = re.compile(r"^(#{1,6})\s+\[([^\]]+)\]\(([^)]+)\)\s*$")
    for line in lines:
        m = heading_link.match(line.strip())
        if m:
            out.append(f"**[{m.group(2)}]({m.group(3)})**")
        else:
            out.append(line)

    text = "\n".join(out)

    # 2) 移除表格（因为入选论文列表已在摘要区展示）
    src_lines = text.splitlines()
    new_lines: list[str] = []
    table_line = re.compile(r"^\|.*\|\s*$")
    i = 0
    while i < len(src_lines):
        line = src_lines[i]
        if table_line.match(line.strip()):
            # 跳过整个表格
            while i < len(src_lines) and table_line.match(src_lines[i].strip()):
                i += 1
            continue
        new_lines.append(line)
        i += 1

    # 移除"## 入选论文一览"标题（因为已在摘要区展示）
    final_lines = []
    for line in new_lines:
        if "## 入选论文一览" in line:
            continue
        final_lines.append(line)

    text = "\n".join(final_lines)
    # 压缩多余空行
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text



