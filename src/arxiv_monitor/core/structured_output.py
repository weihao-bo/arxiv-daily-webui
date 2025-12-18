"""结构化输出工具 - 支持多种方法 + fallback 机制"""
from __future__ import annotations

import json
import re
from typing import Generic, TypeVar

import structlog
from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, ValidationError

logger = structlog.get_logger()

T = TypeVar("T", bound=BaseModel)

# 结构化输出方法优先级
STRUCTURED_OUTPUT_METHODS = ["json_schema", "function_calling", "json_mode"]


class StructuredOutputModel(Generic[T]):
    """
    结构化输出模型包装器

    提供与 LangChain model.with_structured_output() 兼容的接口，
    但内置了多方法尝试和 fallback 机制。
    """

    def __init__(self, model: BaseChatModel, schema: type[T]):
        self.model = model
        self.schema = schema

    async def ainvoke(self, prompt: str) -> T:
        """异步调用，返回结构化输出"""
        return await invoke_with_structured_output(
            model=self.model,
            prompt=prompt,
            schema=self.schema,
            fallback_to_json_parsing=True,
        )

    def invoke(self, prompt: str) -> T:
        """同步调用，返回结构化输出"""
        import asyncio

        return asyncio.get_event_loop().run_until_complete(self.ainvoke(prompt))


async def invoke_with_structured_output(
    model: BaseChatModel,
    prompt: str,
    schema: type[T],
    *,
    fallback_to_json_parsing: bool = True,
) -> T:
    """
    使用结构化输出调用 LLM，支持自动 fallback。

    优先尝试 LangChain 的 with_structured_output 方法（按优先级）：
    1. json_schema - provider 原生结构化输出
    2. function_calling - 通过 tool call 实现
    3. json_mode - JSON 模式（需要在 prompt 中描述 schema）

    如果所有方法都失败，则 fallback 到手动 JSON 解析。

    Args:
        model: LangChain chat model
        prompt: 提示词
        schema: Pydantic schema 类
        fallback_to_json_parsing: 是否启用 fallback 到手动 JSON 解析

    Returns:
        解析后的 Pydantic 对象

    Raises:
        ValueError: 所有方法都失败时抛出
    """
    errors: list[tuple[str, Exception]] = []

    # 尝试各种结构化输出方法
    for method in STRUCTURED_OUTPUT_METHODS:
        try:
            result = await _try_structured_output(model, prompt, schema, method)
            if result is not None:
                logger.debug(
                    "结构化输出成功",
                    method=method,
                    schema=schema.__name__,
                )
                return result
        except NotImplementedError:
            # 该方法不被支持，跳过
            logger.debug(f"结构化输出方法 {method} 不支持，尝试下一个")
            continue
        except Exception as e:
            errors.append((method, e))
            logger.debug(
                f"结构化输出方法 {method} 失败",
                error_type=type(e).__name__,
                error_msg=str(e)[:200],
            )
            continue

    # 所有结构化方法都失败，尝试 fallback
    if fallback_to_json_parsing:
        logger.debug("所有结构化输出方法失败，fallback 到手动 JSON 解析")
        try:
            return await _fallback_json_parsing(model, prompt, schema)
        except Exception as e:
            errors.append(("fallback_json", e))

    # 构建详细错误信息
    error_details = "; ".join(
        f"{method}: {type(err).__name__}({str(err)[:100]})"
        for method, err in errors
    )
    raise ValueError(f"结构化输出全部失败: {error_details}")


async def _try_structured_output(
    model: BaseChatModel,
    prompt: str,
    schema: type[T],
    method: str,
) -> T | None:
    """尝试使用指定方法进行结构化输出"""
    structured_model = model.with_structured_output(
        schema,
        method=method,
        include_raw=True,
    )

    result = await structured_model.ainvoke(prompt)

    # include_raw=True 时返回 dict
    if isinstance(result, dict):
        parsed = result.get("parsed")
        if parsed is not None:
            return parsed

        # parsed 为 None，尝试从 raw 响应手动解析
        raw_msg = result.get("raw")
        if raw_msg is not None:
            raw_text = _extract_text_from_response(raw_msg)
            if raw_text:
                try:
                    payload = _extract_json_object(raw_text)
                    return schema.model_validate(payload)
                except (json.JSONDecodeError, ValidationError, ValueError):
                    pass

        # 检查是否有解析错误
        parsing_error = result.get("parsing_error")
        if parsing_error:
            raise ValueError(f"解析错误: {parsing_error}")

        return None

    # 直接返回 Pydantic 对象（某些情况）
    if isinstance(result, schema):
        return result

    return None


async def _fallback_json_parsing(
    model: BaseChatModel,
    prompt: str,
    schema: type[T],
) -> T:
    """Fallback: 直接调用模型并手动解析 JSON"""
    response = await model.ainvoke(prompt)
    raw_text = _extract_text_from_response(response)

    if not raw_text:
        raise ValueError("模型返回空响应")

    try:
        payload = _extract_json_object(raw_text)
        return schema.model_validate(payload)
    except (json.JSONDecodeError, ValidationError, ValueError) as e:
        logger.error(
            "Fallback JSON 解析失败",
            error_type=type(e).__name__,
            error_msg=str(e),
            raw_preview=raw_text[:500],
        )
        raise


def _extract_text_from_response(resp) -> str:
    """从 LangChain 返回对象中提取文本内容"""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp

    content = getattr(resp, "content", None)
    if content is None:
        return str(resp)

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
            else:
                parts.append(str(item))
        return "".join(parts)

    return str(content)


def _extract_json_object(text: str) -> dict:
    """从模型输出中提取 JSON 对象"""
    text = (text or "").strip()
    if not text:
        raise ValueError("模型输出为空")

    # 去掉 ```json ... ``` 包裹
    fence_match = re.match(
        r"^```(?:json)?\s*(.*?)\s*```$",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if fence_match:
        text = fence_match.group(1).strip()

    # 查找 JSON 对象边界
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("未找到 JSON 对象边界")

    json_str = text[start : end + 1]
    data = json.loads(json_str)
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层不是对象")
    return data
