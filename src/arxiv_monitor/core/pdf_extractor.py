"""PDF 下载与文本提取"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING

import fitz  # pymupdf
import httpx

if TYPE_CHECKING:
    from arxiv_monitor.core.config import PDFConfig

import structlog

logger = structlog.get_logger()

# PDF 下载重试配置
PDF_DOWNLOAD_MAX_RETRIES = 3
PDF_DOWNLOAD_RETRY_DELAY = 2.0  # 秒


class PDFDownloadError(RuntimeError):
    """PDF 下载失败（包含 HTTP/网络/内容类型错误等）"""


class PDFExtractionError(RuntimeError):
    """PDF 解析/提取失败（文件损坏、非 PDF、解析异常等）"""


class PDFExtractor:
    """PDF 下载与文本提取"""

    def __init__(self, config: PDFConfig):
        self.config = config
        self.cache_dir = Path(config.cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _slugify(self, text: str, max_len: int = 60) -> str:
        """生成安全的文件名片段"""
        text = re.sub(r"[\\/:*?\"<>|]", "_", text)
        text = re.sub(r"\\s+", "_", text)
        text = re.sub(r"[^0-9A-Za-z_\\-]+", "_", text)
        return text[:max_len].strip("_") or "paper"

    def _get_cache_path(self, arxiv_id: str, title: str) -> Path:
        """按 arxiv_id + 标题命名的缓存路径"""
        slug = self._slugify(title)
        return self.cache_dir / f"{arxiv_id}_{slug}.pdf"

    async def download_pdf(self, pdf_url: str, arxiv_id: str, title: str) -> Path:
        """下载 PDF (按 arxiv_id+标题缓存)，支持重试"""
        cache_path = self._get_cache_path(arxiv_id, title)

        if cache_path.exists():
            logger.debug("使用缓存的 PDF", pdf_url=pdf_url, path=str(cache_path))
            return cache_path

        logger.info("下载 PDF", pdf_url=pdf_url, arxiv_id=arxiv_id)

        last_error: Exception | None = None

        for attempt in range(1, PDF_DOWNLOAD_MAX_RETRIES + 1):
            try:
                return await self._download_pdf_once(
                    pdf_url, arxiv_id, cache_path, attempt
                )
            except PDFDownloadError as e:
                last_error = e
                # 判断是否可重试（网络错误、5xx 可重试，4xx 不重试）
                error_msg = str(e).lower()
                is_retryable = (
                    "网络错误" in str(e)
                    or "timeout" in error_msg
                    or "connect" in error_msg
                    or any(f"status=5{x}" in error_msg for x in range(10))
                )

                if not is_retryable or attempt >= PDF_DOWNLOAD_MAX_RETRIES:
                    logger.error(
                        "PDF 下载最终失败",
                        arxiv_id=arxiv_id,
                        pdf_url=pdf_url,
                        attempts=attempt,
                        error=str(e),
                    )
                    raise

                logger.warning(
                    f"PDF 下载失败，{PDF_DOWNLOAD_RETRY_DELAY}秒后重试",
                    arxiv_id=arxiv_id,
                    attempt=attempt,
                    max_retries=PDF_DOWNLOAD_MAX_RETRIES,
                    error=str(e),
                )
                await asyncio.sleep(PDF_DOWNLOAD_RETRY_DELAY * attempt)  # 指数退避

        # 不应该到达这里，但为了类型检查
        raise last_error or PDFDownloadError(f"PDF 下载失败: url={pdf_url}")

    async def _download_pdf_once(
        self, pdf_url: str, arxiv_id: str, cache_path: Path, attempt: int
    ) -> Path:
        """单次 PDF 下载尝试"""
        # 启用 follow_redirects 以处理 arXiv 的 301 重定向
        async with httpx.AsyncClient(
            timeout=self.config.download_timeout,
            follow_redirects=True,
        ) as client:
            try:
                response = await client.get(
                    pdf_url,
                    headers={"User-Agent": "arxiv-monitor/1.0"},
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                resp = e.response
                content_type = (resp.headers.get("content-type") or "").lower()
                body_preview = ""
                try:
                    body_preview = resp.text[:200]
                except Exception:  # noqa: BLE001
                    body_preview = "<unavailable>"

                logger.error(
                    "PDF 下载返回错误状态码",
                    arxiv_id=arxiv_id,
                    pdf_url=pdf_url,
                    status_code=resp.status_code,
                    final_url=str(resp.url),
                    content_type=content_type,
                    body_preview=body_preview,
                    attempt=attempt,
                )
                raise PDFDownloadError(
                    f"PDF 下载失败: status={resp.status_code}, url={pdf_url}"
                ) from e
            except httpx.HTTPError as e:
                logger.error(
                    "PDF 下载网络错误",
                    arxiv_id=arxiv_id,
                    pdf_url=pdf_url,
                    error_type=type(e).__name__,
                    error_msg=str(e),
                    attempt=attempt,
                )
                raise PDFDownloadError(f"PDF 下载网络错误: url={pdf_url}, error={e}") from e

            content_type = (response.headers.get("content-type") or "").lower()
            redirect_count = len(response.history) if response.history else 0
            content = response.content

            if not content[:10].lstrip().startswith(b"%PDF"):
                body_preview = ""
                try:
                    body_preview = content[:200].decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    body_preview = "<unavailable>"

                logger.error(
                    "PDF 下载内容疑似非 PDF",
                    arxiv_id=arxiv_id,
                    pdf_url=pdf_url,
                    final_url=str(response.url),
                    status_code=response.status_code,
                    content_type=content_type,
                    redirect_count=redirect_count,
                    body_preview=body_preview,
                    attempt=attempt,
                )
                raise PDFDownloadError(
                    f"PDF 下载内容疑似非 PDF: url={pdf_url}, content_type={content_type}"
                )

            tmp_path = cache_path.with_suffix(cache_path.suffix + ".tmp")
            tmp_path.write_bytes(content)
            tmp_path.replace(cache_path)

        return cache_path

    def extract_text(self, pdf_path: Path) -> str:
        """从 PDF 提取文本"""
        try:
            doc = fitz.open(pdf_path)
            text_parts = []
            pages_to_extract = min(len(doc), self.config.max_pages)

            for page_num in range(pages_to_extract):
                page = doc[page_num]
                text = page.get_text() or ""
                text_parts.append(text)
            doc.close()
        except Exception as e:  # noqa: BLE001
            logger.error(
                "PDF 提取文本失败",
                path=str(pdf_path),
                file_size=pdf_path.stat().st_size if pdf_path.exists() else None,
                error_type=type(e).__name__,
                error_msg=str(e),
            )
            raise PDFExtractionError(f"PDF 提取文本失败: {pdf_path}") from e

        full_text = "\n\n".join(text_parts)

        # 截断到最大字符数
        if len(full_text) > self.config.max_chars:
            full_text = full_text[:self.config.max_chars] + "\n\n[... 文本已截断 ...]"

        return full_text

    async def get_paper_text(self, paper) -> str:
        """获取论文全文（必要时下载）"""
        pdf_path = self._get_cache_path(paper.arxiv_id, paper.title)
        if not pdf_path.exists():
            pdf_path = await self.download_pdf(paper.pdf_url, paper.arxiv_id, paper.title)
        try:
            return self.extract_text(pdf_path)
        except Exception as e:  # noqa: BLE001
            # 常见原因：历史缓存为 HTML/损坏文件。删除缓存后重试一次。
            logger.warning(
                "PDF 缓存解析失败，尝试重新下载一次",
                arxiv_id=paper.arxiv_id,
                pdf_url=paper.pdf_url,
                path=str(pdf_path),
                error_type=type(e).__name__,
                error_msg=str(e),
            )
            try:
                pdf_path.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            pdf_path = await self.download_pdf(paper.pdf_url, paper.arxiv_id, paper.title)
            return self.extract_text(pdf_path)
