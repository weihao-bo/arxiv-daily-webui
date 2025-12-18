"""LangGraph nodes"""
from arxiv_monitor.graph.nodes.abstract_ranker import abstract_rank_papers
from arxiv_monitor.graph.nodes.aggregator import aggregate_analyses
from arxiv_monitor.graph.nodes.arxiv_fetcher import fetch_papers
from arxiv_monitor.graph.nodes.batch_prescreener import batch_prescreen_papers
from arxiv_monitor.graph.nodes.coarse_ranker import coarse_rank_papers
from arxiv_monitor.graph.nodes.deduplicator import deduplicate_papers
from arxiv_monitor.graph.nodes.email_sender import send_emails
from arxiv_monitor.graph.nodes.intent_extractor import extract_intent
from arxiv_monitor.graph.nodes.lark_notifier import send_lark_notification
from arxiv_monitor.graph.nodes.paper_analyzer import analyze_single_paper
from arxiv_monitor.graph.nodes.report_generator import generate_report

__all__ = [
    "extract_intent",
    "fetch_papers",
    "deduplicate_papers",
    "batch_prescreen_papers",  # 已弃用，保留兼容性
    "coarse_rank_papers",  # 阶段1: 粗排（仅标题）
    "abstract_rank_papers",  # 阶段2: 摘要分析（标题+摘要）
    "analyze_single_paper",  # 阶段3: PDF 深度分析
    "aggregate_analyses",
    "generate_report",
    "send_emails",
    "send_lark_notification",
]
