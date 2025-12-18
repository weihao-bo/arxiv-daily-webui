"""配置加载与校验"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class ProviderConfig(BaseModel):
    """LLM Provider 配置"""
    type: Literal["openai", "openai_compatible"]
    api_key_env: str
    base_url: str | None = None
    models: list[str] = Field(default_factory=list)


class RetryConfig(BaseModel):
    """重试配置"""
    max_attempts: int = 3
    min_wait: float = 1
    max_wait: float = 60
    exponential_base: float = 2


class PDFConfig(BaseModel):
    """PDF 分析配置"""
    max_pages: int = 20
    max_chars: int = 50000
    download_timeout: int = 60
    cache_dir: str = "./data/pdf_cache"


class AnalysisConfig(BaseModel):
    """论文分析配置"""
    mode: Literal["abstract_only", "with_pdf"] = "abstract_only"
    pdf: PDFConfig = Field(default_factory=PDFConfig)


class AbstractRankConfig(BaseModel):
    """摘要分析筛选配置 - 基于标题+摘要重新评分并过滤"""
    threshold: int = Field(default=3, ge=1, le=5, description="摘要分析阈值 1-5")
    top_k: int = Field(default=20, ge=1, description="摘要分析后选多少篇进入 PDF 分析")


class ReanalysisConfig(BaseModel):
    """重新分析配置"""
    force: bool = False  # 为 True 时忽略已分析缓存，全部重跑


class ReportConfig(BaseModel):
    """报告配置"""
    # min_relevance 已弃用 - 报告不再按阈值过滤，所有论文按评分排序推送
    force_send: bool = False  # 即使没有新分析结果也发送报告


class PrescreeningConfig(BaseModel):
    """预筛选配置（已弃用，保留兼容性）"""
    # min_score 已弃用，统一使用 report.min_relevance
    batch_size: int = Field(default=10, description="每批论文数")


class CoarseRankConfig(BaseModel):
    """粗排配置 (Phase 3) - 粗排是必须流程，不可关闭"""
    # 移除 enabled 字段，粗排是必须流程
    threshold: int = Field(default=2, ge=1, le=5, description="分数阈值 1-5")
    top_k: int = Field(default=40, ge=1, description="粗排后选多少篇进入精分析")
    batch_size: int = Field(default=10, ge=1, description="每批论文数")
    model: str | None = None  # None 表示使用 keyword_model


class EmailConfig(BaseModel):
    """邮件配置"""
    enabled: bool = True
    smtp_server: str = "smtp.gmail.com"
    smtp_port: int = 587
    sender_email: str = ""
    recipients: list[str] = Field(default_factory=list)
    allow_resend: bool = False  # 默认同一 run 只发一次


class LarkConfig(BaseModel):
    """Lark 机器人推送配置"""

    enabled: bool = False
    webhook_url: str = ""  # 兼容旧配置，单个 webhook
    webhook_urls: list[str] = Field(default_factory=list)  # 支持多个 webhook
    max_chars: int = 0  # 0 表示不截断；>0 时按上限截断
    allow_resend: bool = False  # 默认同一 run 只发一次

    @model_validator(mode="after")
    def validate_lark(self):
        if self.enabled:
            # 如果没有 webhook_urls，但有 webhook_url，则迁移
            if not self.webhook_urls and self.webhook_url:
                self.webhook_urls = [self.webhook_url]
            if not self.webhook_urls:
                raise ValueError("启用 Lark 推送但 webhook_urls 为空")
        return self


class LLMConfig(BaseModel):
    """LLM 使用配置"""
    keyword_model: str = "openai:gpt-4o-mini"
    analysis_model: str = "openai:gpt-4o"
    temperature: float = 0.3
    max_concurrent: int = 5
    request_timeout: int = 120


class ArxivConfig(BaseModel):
    """arXiv 配置"""
    default_categories: list[str] = Field(
        default_factory=lambda: ["cs.AI", "cs.CV", "cs.CL", "cs.LG"]
    )
    max_results_per_search: int = 2000  # 获取上限，实际数量由时间范围决定，由粗排筛选
    request_timeout: int = 30
    rate_limit: float = 1.0


class SchedulerConfig(BaseModel):
    """定时任务配置"""
    enabled: bool = False
    cron: str = "0 6 * * 1-5"


class Config(BaseModel):
    """主配置"""
    topic: str = ""
    time_range: Literal["today", "3days", "week", "custom"] = "today"
    start_date: str | None = None
    end_date: str | None = None

    output_dir: str = "./outputs"
    database_path: str = "./data/monitor.db"
    checkpoint_path: str = "./data/checkpoints.db"

    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    reanalysis: ReanalysisConfig = Field(default_factory=ReanalysisConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    prescreening: PrescreeningConfig = Field(default_factory=PrescreeningConfig)
    coarse_rank: CoarseRankConfig = Field(default_factory=CoarseRankConfig)
    abstract_rank: AbstractRankConfig = Field(default_factory=AbstractRankConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    email: EmailConfig = Field(default_factory=EmailConfig)
    lark: LarkConfig = Field(default_factory=LarkConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    arxiv: ArxivConfig = Field(default_factory=ArxivConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)

    @model_validator(mode="after")
    def validate_config(self):
        """启动时自检"""
        errors = []

        # 1. 检查 topic 非空
        if not self.topic.strip():
            errors.append("topic 不能为空")

        # 2. 检查 providers 中引用的环境变量存在
        for name, provider in self.providers.items():
            if not os.environ.get(provider.api_key_env):
                errors.append(
                    f"Provider '{name}' 的 API Key 环境变量 '{provider.api_key_env}' 未设置"
                )

        # 3. 检查使用的模型在 providers 中定义
        for model_field in ["keyword_model", "analysis_model"]:
            model_spec = getattr(self.llm, model_field)
            provider_name = model_spec.split(":")[0]
            if provider_name not in self.providers:
                errors.append(
                    f"模型 '{model_spec}' 使用的 provider '{provider_name}' 未在 providers 中定义"
                )

        # 4. 检查邮件配置
        if self.email.enabled:
            if not self.email.sender_email:
                errors.append("启用邮件但 sender_email 为空")
            if not self.email.recipients:
                errors.append("启用邮件但 recipients 为空")
            if not os.environ.get("SMTP_PASSWORD"):
                errors.append("启用邮件但 SMTP_PASSWORD 环境变量未设置")

        # 5. 检查 Lark 配置
        if self.lark.enabled:
            if not (self.lark.webhook_urls or self.lark.webhook_url):
                errors.append("启用 Lark 推送但 webhook_urls 为空")

        # 6. 检查 custom 时间范围的日期
        if self.time_range == "custom":
            if not self.start_date or not self.end_date:
                errors.append("time_range=custom 时必须设置 start_date 和 end_date")

        if errors:
            raise ValueError("配置校验失败:\n" + "\n".join(f"  - {e}" for e in errors))

        return self

    @classmethod
    def from_job(cls, job: dict[str, Any], global_settings: dict[str, str]) -> Config:
        """
        从 Job 记录构建完整配置对象

        Args:
            job: jobs 表记录
            global_settings: global_settings 表数据
        """
        # 获取全局默认值
        g_llm = json.loads(global_settings.get("llm", "{}"))
        g_email = json.loads(global_settings.get("email", "{}"))
        g_providers = json.loads(global_settings.get("providers", "{}"))
        g_arxiv = json.loads(global_settings.get("arxiv", "{}"))

        # 构建 providers 配置
        providers = {}
        for name, provider_data in g_providers.items():
            providers[name] = ProviderConfig(**provider_data)

        return cls(
            # 基础配置
            topic=job["topic"],
            time_range=job.get("time_range", "week"),
            start_date=job.get("start_date"),
            end_date=job.get("end_date"),

            # 分析配置
            analysis=AnalysisConfig(
                mode=job.get("analysis_mode", "abstract_only"),
                pdf=PDFConfig(
                    max_pages=job.get("pdf_max_pages", 20),
                    max_chars=job.get("pdf_max_chars", 50000),
                ),
            ),

            # 报告配置 - min_relevance 已弃用，不再过滤
            report=ReportConfig(
                force_send=bool(job.get("force_send_report", False)),
            ),

            # 摘要分析筛选配置 - 基于标题+摘要重新评分并过滤
            abstract_rank=AbstractRankConfig(
                threshold=(
                    job.get("abstract_rank_threshold")
                    if job.get("abstract_rank_threshold") is not None
                    else 3
                ),
                top_k=(
                    job.get("abstract_rank_top_k")
                    if job.get("abstract_rank_top_k") is not None
                    else 20
                ),
            ),

            # LLM 配置（job 级覆盖全局）
            # 重要：使用 is not None 判断，避免 0 值被误判为空
            llm=LLMConfig(
                keyword_model=(
                    job.get("llm_keyword_model")
                    if job.get("llm_keyword_model") is not None
                    else g_llm.get("keyword_model", "openai:gpt-4o-mini")
                ),
                analysis_model=(
                    job.get("llm_analysis_model")
                    if job.get("llm_analysis_model") is not None
                    else g_llm.get("analysis_model", "openai:gpt-4o")
                ),
                temperature=(
                    job.get("llm_temperature")
                    if job.get("llm_temperature") is not None
                    else g_llm.get("temperature", 0.3)
                ),
                max_concurrent=(
                    job.get("llm_max_concurrent")
                    if job.get("llm_max_concurrent") is not None
                    else g_llm.get("max_concurrent", 5)
                ),
            ),

            # 邮件配置
            email=EmailConfig(
                enabled=bool(job.get("email_enabled", False)),
                recipients=json.loads(job.get("email_recipients") or "[]"),
                smtp_server=g_email.get("smtp_server", "smtp.qq.com"),
                smtp_port=g_email.get("smtp_port", 465),
                sender_email=g_email.get("sender_email", ""),
                allow_resend=bool(job.get("allow_resend", False)),
            ),

            # 飞书配置
            lark=LarkConfig(
                enabled=bool(job.get("lark_enabled", False)),
                webhook_url=job.get("lark_webhook_url", ""),
                webhook_urls=json.loads(job.get("lark_webhook_urls") or "[]"),
                allow_resend=bool(job.get("allow_resend", False)),
            ),

            # 全局配置
            providers=providers,

            # arXiv 配置（job 级分类覆盖全局）
            arxiv=ArxivConfig(
                default_categories=_parse_arxiv_categories(
                    job.get("arxiv_categories"),
                    g_arxiv.get("default_categories"),
                ),
                max_results_per_search=g_arxiv.get("max_results_per_search", 200),
                request_timeout=g_arxiv.get("request_timeout", 30),
                rate_limit=g_arxiv.get("rate_limit", 1.0),
            ),

            # 重新分析配置
            reanalysis=ReanalysisConfig(
                force=bool(job.get("force_reanalysis", False)),
            ),

            # 预筛选配置（min_score 已弃用，使用 report.min_relevance）
            prescreening=PrescreeningConfig(),

            # Phase 3: 粗排配置 - 粗排是必须流程，移除 enabled
            # threshold/top_k 使用 is not None 回退默认值，避免 0 被误判为空
            coarse_rank=CoarseRankConfig(
                threshold=(
                    job.get("coarse_rank_threshold")
                    if job.get("coarse_rank_threshold") is not None
                    else 2
                ),
                top_k=(
                    job.get("coarse_rank_top_k")
                    if job.get("coarse_rank_top_k") is not None
                    else 40
                ),
            ),

            retry=RetryConfig(),
            scheduler=SchedulerConfig(),
        )


def _parse_arxiv_categories(
    job_categories: str | None,
    global_categories: list[str] | None,
) -> list[str]:
    """解析 arXiv 分类配置"""
    default = ["cs.AI", "cs.CV", "cs.CL", "cs.LG"]

    # 优先使用 job 级配置
    if job_categories:
        try:
            parsed = json.loads(job_categories)
            if isinstance(parsed, list) and parsed:
                return parsed
        except json.JSONDecodeError:
            pass

    # 回退到全局配置
    if global_categories and isinstance(global_categories, list):
        return global_categories

    return default


def load_config(config_path: str | Path = "config.yaml") -> Config:
    """加载并校验配置文件"""
    config_path = Path(config_path)

    if not config_path.exists():
        raise FileNotFoundError(f"配置文件不存在: {config_path}")

    with open(config_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    # 创建必要的目录
    config = Config.model_validate(data)

    Path(config.output_dir).mkdir(parents=True, exist_ok=True)
    Path(config.database_path).parent.mkdir(parents=True, exist_ok=True)
    Path(config.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)

    if config.analysis.mode == "with_pdf":
        Path(config.analysis.pdf.cache_dir).mkdir(parents=True, exist_ok=True)

    return config
