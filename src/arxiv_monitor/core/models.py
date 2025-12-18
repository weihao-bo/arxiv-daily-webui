"""LLM 模型管理器"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from langchain_openai import ChatOpenAI

from arxiv_monitor.core.structured_output import StructuredOutputModel

if TYPE_CHECKING:
    from pydantic import BaseModel

    from arxiv_monitor.core.config import Config


class ModelManager:
    """LLM 模型管理器，支持多 Provider"""

    def __init__(self, config: Config):
        self.config = config
        self._models: dict[str, ChatOpenAI] = {}

    def _parse_model_spec(self, model_spec: str) -> tuple[str, str]:
        """解析模型规格 'provider:model_name'"""
        parts = model_spec.split(":", 1)
        if len(parts) != 2:
            raise ValueError(f"模型规格格式错误: {model_spec}，应为 'provider:model_name'")
        return parts[0], parts[1]

    def get_model(
        self,
        model_spec: str,
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> ChatOpenAI:
        """获取 LLM 模型实例"""
        provider_name, model_name = self._parse_model_spec(model_spec)

        if provider_name not in self.config.providers:
            raise ValueError(f"Provider '{provider_name}' 未在配置中定义")

        provider = self.config.providers[provider_name]
        api_key = os.environ.get(provider.api_key_env, "")

        cache_key = f"{model_spec}:{temperature}:{timeout}"
        if cache_key in self._models:
            return self._models[cache_key]

        kwargs: dict[str, Any] = {
            "model": model_name,
            "api_key": api_key,
            "temperature": temperature or self.config.llm.temperature,
            "timeout": timeout or self.config.llm.request_timeout,
        }

        if provider.type == "openai_compatible" and provider.base_url:
            kwargs["base_url"] = provider.base_url

        model = ChatOpenAI(**kwargs)
        self._models[cache_key] = model
        return model

    def get_structured_model(
        self,
        model_spec: str,
        schema: type[BaseModel],
        temperature: float | None = None,
        timeout: int | None = None,
    ) -> StructuredOutputModel:
        """
        获取结构化输出模型（带 fallback 机制）

        返回 StructuredOutputModel 包装器，支持：
        - 优先尝试 LangChain 结构化输出方法（json_schema > function_calling > json_mode）
        - 自动 fallback 到手动 JSON 解析
        """
        model = self.get_model(model_spec, temperature, timeout)
        return StructuredOutputModel(model, schema)
