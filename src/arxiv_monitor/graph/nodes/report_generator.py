"""Report generation node"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from jinja2 import Environment, FileSystemLoader
from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()

# 主题关键词映射表（用于生成简短标题）
TOPIC_KEYWORDS = {
    "memory": "Memory",
    "记忆": "Memory",
    "agent": "Agent",
    "智能体": "Agent",
    "llm": "LLM",
    "大模型": "LLM",
    "mllm": "MLLM",
    "多模态": "多模态",
    "rag": "RAG",
    "检索": "RAG",
    "reasoning": "推理",
    "推理": "推理",
    "code": "代码",
    "代码": "代码",
    "math": "数学",
    "数学": "数学",
    "benchmark": "Benchmark",
    "评测": "评测",
    "个性化": "个性化",
    "personalization": "个性化",
}


def _generate_short_title(topic: str) -> str:
    """
    从主题中提取关键词生成简短标题

    例如：
    - "LLM memory, MLLM memory, Agent memory..." -> "Memory 相关论文"
    - "RAG 检索增强生成" -> "RAG 相关论文"
    """
    topic_lower = topic.lower()

    # 匹配关键词
    matched = []
    for keyword, label in TOPIC_KEYWORDS.items():
        if keyword in topic_lower and label not in matched:
            matched.append(label)

    if matched:
        # 取前两个关键词
        return " / ".join(matched[:2]) + " 相关论文"

    # 如果没有匹配，截取主题前 20 字符
    short = topic[:20].strip()
    if len(topic) > 20:
        short += "..."
    return short + " 相关论文"


async def generate_report(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    生成 Markdown 和 HTML 报告

    核心原则：
    - 每次执行都生成报告
    - 只推送符合当前时间范围 + 主题的论文
    - 不从历史数据库加载（每次运行独立）
    - 无论文时，生成"无论文说明"报告（含周末说明等）
    """
    configurable = config.get("configurable", {})
    output_dir = Path(configurable.get("output_dir", "./outputs"))
    cfg = configurable.get("cfg")
    reporter: ProgressReporter | None = configurable.get("reporter")

    # 上报进度
    if reporter:
        reporter.report(stage="reporting", progress=90)

    analyses = state.get("analyses", [])
    failed = state.get("failed_analyses", [])
    topic = state["topic"]
    topic_intent = state.get("topic_intent")
    date_adjustment_note = state.get("date_adjustment_note")

    # 确保输出目录存在
    output_dir.mkdir(parents=True, exist_ok=True)

    # 无论文的情况：生成"无论文说明"报告
    if not analyses:
        logger.info("无论文，生成说明报告")
        return _generate_no_paper_report(
            output_dir=output_dir,
            topic=topic,
            time_range=state["time_range"],
            categories=getattr(cfg.arxiv, "default_categories", []),
            topic_intent=topic_intent,
            date_adjustment_note=date_adjustment_note,
        )

    # 去重并按相关度排序（不再过滤，所有论文按评分排序推送）
    unique: dict[str, Any] = {}
    for analysis in analyses:
        existing = unique.get(analysis.arxiv_id)
        if not existing or analysis.relevance_score > existing.relevance_score:
            unique[analysis.arxiv_id] = analysis

    # 按相关度从高到低排序，不再按 min_relevance 过滤
    sorted_analyses = sorted(unique.values(), key=lambda x: x.relevance_score, reverse=True)

    # 生成简短标题：从主题中提取关键词
    report_date = datetime.now(UTC).strftime("%m-%d")
    short_title = _generate_short_title(topic)

    # 准备模板数据
    template_data = {
        "topic": topic,
        "short_title": short_title,
        "report_date": report_date,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "time_range": state["time_range"],
        "analysis_mode": state.get("analysis_mode"),
        "reanalysis": state.get("reanalysis", False),
        # 三阶段漏斗统计
        "total_papers": len(state.get("all_papers", [])),
        "new_papers": len(state.get("new_papers", [])),
        "coarse_rank_threshold": state.get("coarse_rank_threshold", 2),
        "coarse_rank_count": state.get("coarse_rank_count", 0),
        "abstract_rank_threshold": state.get("abstract_rank_threshold", 3),
        "abstract_rank_count": state.get("abstract_rank_count", 0),
        "analyzed_papers": len(sorted_analyses),
        "failed_papers": len(failed),
        "topic_intent": topic_intent,
        "analyses": sorted_analyses,
        "failed_analyses": failed,
        "date_adjustment_note": date_adjustment_note,  # 周末调整说明
    }

    # 查找模板目录
    template_dir = Path(__file__).parent.parent.parent.parent.parent / "templates"
    if not template_dir.exists():
        # 使用内置模板
        md_content = _generate_default_md_report(template_data)
        html_content = _generate_default_html_report(template_data)
    else:
        # 启用 HTML autoescape 防止注入
        env = Environment(
            loader=FileSystemLoader(template_dir),
            autoescape=True,  # 自动转义 HTML 特殊字符
        )

        # 生成 Markdown 报告
        try:
            md_template = env.get_template("report.md.jinja2")
            md_content = md_template.render(**template_data)
        except Exception:
            md_content = _generate_default_md_report(template_data)

        # 生成 HTML 报告
        try:
            html_template = env.get_template("email.html.jinja2")
            html_content = html_template.render(**template_data)
        except Exception:
            html_content = _generate_default_html_report(template_data)

    # 保存报告
    md_path = output_dir / "report.md"
    html_path = output_dir / "report.html"

    md_path.write_text(md_content, encoding="utf-8")
    html_path.write_text(html_content, encoding="utf-8")

    logger.info(
        "报告生成完成",
        md_path=str(md_path),
        html_path=str(html_path),
    )

    return {
        "report_md_path": str(md_path),
        "report_html_path": str(html_path),
        # 所有论文按评分排序推送，不再过滤
        "analyses": sorted_analyses,
    }


def _generate_no_paper_report(
    output_dir: Path,
    topic: str,
    time_range: str,
    categories: list[str],
    topic_intent,
    date_adjustment_note: str | None,
) -> dict:
    """
    生成"无论文说明"报告

    当 force_send 启用但没有符合条件的论文时调用
    """
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    categories_str = ", ".join(categories) if categories else "未指定"

    # 构建意图说明
    intent_section = ""
    if topic_intent:
        intent_section = f"\n**研究意图**: {topic_intent.intent_description}\n"

    # 周末调整说明
    date_note_section = ""
    if date_adjustment_note:
        date_note_section = f"\n{date_adjustment_note}\n"

    # Markdown 报告
    md_content = f"""# arXiv 论文监控报告

**研究主题**: {topic}

**生成时间**: {generated_at}

**时间范围**: {time_range}

**搜索分类**: {categories_str}
{date_note_section}
---

## 📭 本期无符合条件的论文

在上述时间范围和分类中，未找到与研究意图相关的新论文。

**可能原因**：
- 该领域在此时间段内确实没有新发表
- 研究意图范围可能需要调整
- arXiv 在周末/假期不更新
{intent_section}
---

*报告生成时间: {generated_at}*
"""

    # HTML 报告
    date_note_html = ""
    if date_adjustment_note:
        date_note_html = (
            '<div style="background: #fff3cd; padding: 10px; '
            f'border-radius: 5px; margin: 10px 0;">{date_adjustment_note}</div>'
        )
    intent_html = ""
    if topic_intent:
        intent_html = f"<p><strong>研究意图</strong>: {topic_intent.intent_description}</p>"

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>arXiv 论文监控报告 - {topic}</title>
        <style>
            body {{
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                max-width: 800px; margin: 0 auto; padding: 20px;
            }}
            h1 {{ color: #333; }}
            h2 {{ color: #666; }}
            .no-paper {{
                background: #f8f9fa; padding: 20px; border-radius: 10px;
                text-align: center; margin: 20px 0;
            }}
            .no-paper-icon {{ font-size: 48px; margin-bottom: 10px; }}
        </style>
    </head>
    <body>
        <h1>arXiv 论文监控报告</h1>
        <p><strong>研究主题:</strong> {topic}</p>
        <p><strong>时间范围:</strong> {time_range}</p>
        <p><strong>搜索分类:</strong> {categories_str}</p>
        {date_note_html}

        <div class="no-paper">
            <div class="no-paper-icon">📭</div>
            <h2>本期无符合条件的论文</h2>
            <p>在上述时间范围和分类中，未找到与研究意图相关的新论文。</p>
            <p><strong>可能原因：</strong></p>
            <ul style="text-align: left; display: inline-block;">
                <li>该领域在此时间段内确实没有新发表</li>
                <li>研究意图范围可能需要调整</li>
                <li>arXiv 在周末/假期不更新</li>
            </ul>
        </div>

        {intent_html}

        <hr>
        <p style="color: #666; font-size: 12px;">报告生成时间: {generated_at}</p>
    </body>
    </html>
    """

    # 保存报告
    md_path = output_dir / "report.md"
    html_path = output_dir / "report.html"

    md_path.write_text(md_content, encoding="utf-8")
    html_path.write_text(html_content, encoding="utf-8")

    logger.info(
        "无论文说明报告生成完成",
        md_path=str(md_path),
        html_path=str(html_path),
    )

    return {
        "report_md_path": str(md_path),
        "report_html_path": str(html_path),
    }


def _generate_default_md_report(data: dict) -> str:
    """生成默认的 Markdown 报告"""
    # 生成标题
    short_title = data.get("short_title", "论文")
    report_date = data.get("report_date", "")

    lines = [
        f"# {short_title}（{report_date}）",
        "",
        f"**研究主题**: {data['topic']}",
        "",
        f"**生成时间**: {data['generated_at']}",
        "",
        f"**时间范围**: {data['time_range']}",
        "",
    ]

    # 周末调整说明
    if data.get("date_adjustment_note"):
        lines.extend([data["date_adjustment_note"], ""])

    # 三阶段漏斗统计
    coarse_threshold = data.get("coarse_rank_threshold", 2)
    coarse_count = data.get("coarse_rank_count", 0)
    abstract_threshold = data.get("abstract_rank_threshold", 3)
    abstract_count = data.get("abstract_rank_count", 0)

    lines.extend([
        "## 📊 统计摘要",
        "",
        f"• 获取论文: {data['total_papers']}",
        f"• 去重后: {data['new_papers']}",
        f"• 粗排入选: {coarse_count} (阈值 >= {coarse_threshold})",
        f"• 摘要分析入选: {abstract_count} (阈值 >= {abstract_threshold})",
        f"• 深度分析: {data['analyzed_papers']}",
        f"• 分析失败: {data['failed_papers']}",
        "",
    ])

    if data.get("topic_intent"):
        lines.extend([
            "## 研究意图",
            "",
            f"{data['topic_intent'].intent_description}",
            "",
        ])

    lines.extend([
        "## 入选论文一览",
        "",
        "| 标题 | 相关度 | 一句话亮点 |",
        "| --- | --- | --- |",
    ])

    for analysis in data["analyses"]:
        lines.append(
            f"| [{analysis.title}](#paper-{analysis.arxiv_id}) | "
            f"{analysis.relevance_score}/5 | {analysis.one_line_highlight} |"
        )

    lines.append("")
    lines.append("## 论文分析")
    lines.append("")

    for analysis in data["analyses"]:
        lines.append(f"<a id=\"paper-{analysis.arxiv_id}\"></a>")
        relevance_stars = "★" * analysis.relevance_score + "☆" * (5 - analysis.relevance_score)
        lines.extend([
            f"### [{analysis.title}](https://arxiv.org/abs/{analysis.arxiv_id})",
            "",
            f"**arXiv ID**: {analysis.arxiv_id}",
            "",
            f"**相关度**: {relevance_stars} ({analysis.relevance_score}/5)",
            "",
            f"**一句话亮点**: {analysis.one_line_highlight}",
            "",
            f"**研究动机**: {analysis.motivation}",
            "",
            f"**核心方法**: {analysis.method}",
            "",
            f"**主要实验**: {analysis.experiments}",
            "",
            f"**结论启示**: {analysis.conclusion}",
            "",
            f"**关键词**: {', '.join(analysis.tags)}",
            "",
        ])
        if analysis.limitations:
            lines.append(f"**局限性**: {analysis.limitations}")
            lines.append("")
        lines.append("---")
        lines.append("")

    if data["failed_analyses"]:
        lines.extend([
            "## 分析失败的论文",
            "",
        ])
        for failed in data["failed_analyses"]:
            title = failed["title"][:50]
            error = failed["error"][:50]
            lines.append(f"- [{failed['arxiv_id']}] {title}... - {error}")
        lines.append("")

    return "\n".join(lines)


def _generate_default_html_report(data: dict) -> str:
    """生成默认的 HTML 报告"""
    # 生成标题
    short_title = data.get("short_title", "论文")
    report_date = data.get("report_date", "")

    # 周末调整说明
    date_note_html = ""
    if data.get("date_adjustment_note"):
        date_note_html = (
            '<div style="background: #fff3cd; padding: 10px; '
            f'border-radius: 5px; margin: 10px 0;">{data["date_adjustment_note"]}</div>'
        )

    # 三阶段漏斗统计
    coarse_threshold = data.get("coarse_rank_threshold", 2)
    coarse_count = data.get("coarse_rank_count", 0)
    abstract_threshold = data.get("abstract_rank_threshold", 3)
    abstract_count = data.get("abstract_rank_count", 0)

    summary_rows = ""
    analyses_html = ""
    for analysis in data["analyses"]:
        relevance_stars = "★" * analysis.relevance_score + "☆" * (5 - analysis.relevance_score)
        summary_rows += f"""
        <tr>
            <td><a href="#paper-{analysis.arxiv_id}">{analysis.title}</a></td>
            <td>{analysis.relevance_score}/5</td>
            <td>{analysis.one_line_highlight}</td>
        </tr>
        """

        # 构建局限性 HTML
        limitations_html = ""
        if analysis.limitations:
            limitations_html = f"<p><strong>局限性:</strong> {analysis.limitations}</p>"

        analyses_html += f"""
        <div id="paper-{analysis.arxiv_id}" style="margin-bottom: 20px; padding: 15px;
             border: 1px solid #ddd; border-radius: 5px;">
            <h3><a href="https://arxiv.org/abs/{analysis.arxiv_id}">{analysis.title}</a></h3>
            <p><strong>arXiv ID:</strong> {analysis.arxiv_id}</p>
            <p><strong>相关度:</strong> {relevance_stars} ({analysis.relevance_score}/5)</p>
            <p><strong>一句话亮点:</strong> {analysis.one_line_highlight}</p>
            <p><strong>研究动机:</strong> {analysis.motivation}</p>
            <p><strong>核心方法:</strong> {analysis.method}</p>
            <p><strong>主要实验:</strong> {analysis.experiments}</p>
            <p><strong>结论启示:</strong> {analysis.conclusion}</p>
            <p><strong>关键词:</strong> {', '.join(analysis.tags)}</p>
            {limitations_html}
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>{short_title}（{report_date}）</title>
        <style>
            body {{
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                max-width: 800px; margin: 0 auto; padding: 20px;
            }}
            h1 {{ color: #333; }}
            h2 {{ color: #666; border-bottom: 1px solid #eee; padding-bottom: 10px; }}
            h3 {{ color: #333; margin-bottom: 10px; }}
            h3 a {{ color: #0066cc; text-decoration: none; }}
            h3 a:hover {{ text-decoration: underline; }}
            p {{ line-height: 1.6; }}
            .stats {{
                background: #f5f5f5; padding: 15px;
                border-radius: 5px; margin-bottom: 20px;
            }}
        </style>
    </head>
    <body>
        <h1>{short_title}（{report_date}）</h1>
        <p><strong>研究主题:</strong> {data['topic']}</p>
        <p><strong>生成时间:</strong> {data['generated_at']}</p>
        {date_note_html}

        <div class="stats">
            <h2>📊 统计摘要</h2>
            <ul>
                <li>获取论文: {data['total_papers']}</li>
                <li>去重后: {data['new_papers']}</li>
                <li>粗排入选: {coarse_count} (阈值 >= {coarse_threshold})</li>
                <li>摘要分析入选: {abstract_count} (阈值 >= {abstract_threshold})</li>
                <li>深度分析: {data['analyzed_papers']}</li>
                <li>分析失败: {data['failed_papers']}</li>
            </ul>
        </div>

        <h2>入选论文一览</h2>
        <table style="width:100%; border-collapse: collapse; margin-bottom:20px;">
            <thead>
                <tr style="background:#f5f5f5;">
                    <th style="border:1px solid #e0e0e0; padding:8px;">标题</th>
                    <th style="border:1px solid #e0e0e0; padding:8px;">相关度</th>
                    <th style="border:1px solid #e0e0e0; padding:8px;">一句话亮点</th>
                </tr>
            </thead>
            <tbody>
                {summary_rows}
            </tbody>
        </table>

        <h2>论文分析</h2>
        {analyses_html}
    </body>
    </html>
    """
