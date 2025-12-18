"""论文信息 Schema"""
from datetime import datetime

from pydantic import BaseModel, Field


class Paper(BaseModel):
    """arXiv 论文信息 (扩展字段)"""
    arxiv_id: str = Field(description="arXiv ID，如 2412.12345")
    title: str = Field(description="论文标题")
    authors: list[str] = Field(description="作者列表")
    abstract: str = Field(description="摘要")
    published: datetime = Field(description="发布时间 (UTC)")
    updated: datetime | None = Field(default=None, description="更新时间 (UTC)")
    categories: list[str] = Field(description="arXiv 分类列表")
    primary_category: str | None = Field(default=None, description="主分类")
    pdf_url: str = Field(description="PDF 链接")
    abs_url: str = Field(description="摘要页链接")
    doi: str | None = Field(default=None, description="DOI")
    comment: str | None = Field(default=None, description="作者备注")
