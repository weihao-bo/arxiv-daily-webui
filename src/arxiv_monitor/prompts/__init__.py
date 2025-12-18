"""Prompt templates"""
from arxiv_monitor.prompts.batch_prescreening import BATCH_PRESCREENING_PROMPT
from arxiv_monitor.prompts.intent_extraction import INTENT_EXTRACTION_PROMPT
from arxiv_monitor.prompts.paper_analysis import PAPER_ANALYSIS_PROMPT

__all__ = [
    "INTENT_EXTRACTION_PROMPT",
    "PAPER_ANALYSIS_PROMPT",
    "BATCH_PRESCREENING_PROMPT",
]
