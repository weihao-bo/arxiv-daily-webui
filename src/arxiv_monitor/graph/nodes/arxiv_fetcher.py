"""arXiv paper fetcher node - RSS + Search API 混合策略"""
from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

import arxiv
import feedparser
import structlog
from langchain_core.runnables import RunnableConfig

from arxiv_monitor.schemas.paper import Paper

if TYPE_CHECKING:
    from arxiv_monitor.core.progress import ProgressReporter

logger = structlog.get_logger()

# arXiv request delay (seconds)
ARXIV_REQUEST_DELAY = 3.0

# ===== 数据获取策略说明 =====
# 混合使用 RSS Feed + Search API
#
# 策略选择依据：
# - RSS Feed: 实时更新（美东 20:00），但只有当天数据
# - Search API: 有历史数据，但索引延迟 2-3 天
#
# 时间范围 → 数据源映射：
# - today: 使用 RSS Feed（实时，无延迟）
# - 3days/week/custom: 使用 Search API（有历史数据）
#
# arXiv 公告时间：
# - 美东时间 20:00（UTC 01:00，北京时间 09:00）
# - 周五周六不公告新论文
#
# 去重通过数据库实现，每日运行时自动过滤已分析的论文


def _build_submitteddate_query(start_time: datetime, end_time: datetime) -> str:
    """
    构建 arXiv submittedDate 时间约束查询

    Args:
        start_time: 开始时间 (datetime with tzinfo)
        end_time: 结束时间 (datetime with tzinfo)

    Returns:
        时间约束查询字符串，如 "submittedDate:[202412010000 TO 202412122359]"
    """
    # 格式：YYYYMMDDHHMM (12位，GMT/UTC)
    start_str = start_time.strftime("%Y%m%d%H%M")
    end_str = end_time.strftime("%Y%m%d%H%M")
    return f"submittedDate:[{start_str} TO {end_str}]"


def _result_to_paper(result: arxiv.Result) -> Paper:
    """将 arxiv.Result 转换为 Paper 对象"""
    arxiv_id = result.entry_id.split("/")[-1]
    # 去掉版本号
    arxiv_id = re.sub(r"v\d+$", "", arxiv_id)

    return Paper(
        arxiv_id=arxiv_id,
        title=result.title.replace("\n", " "),
        authors=[a.name for a in result.authors],
        abstract=result.summary.replace("\n", " "),
        published=result.published,
        updated=result.updated,
        categories=result.categories,
        primary_category=result.primary_category,
        pdf_url=result.pdf_url,
        abs_url=result.entry_id,
        doi=result.doi,
        comment=result.comment,
    )


def _rss_entry_to_paper(entry: dict, category: str) -> Paper | None:
    """
    将 RSS entry 转换为 Paper 对象

    Args:
        entry: feedparser 解析的 RSS entry
        category: RSS 来源分类（如 cs.AI）

    Returns:
        Paper 对象，解析失败返回 None
    """
    try:
        # 提取 arxiv_id
        link = entry.get("link", "")
        arxiv_id_match = re.search(r"abs/(\d+\.\d+)", link)
        if not arxiv_id_match:
            return None
        arxiv_id = arxiv_id_match.group(1)

        # 标题（去除换行）
        title = entry.get("title", "").replace("\n", " ").strip()
        if not title:
            return None

        # 摘要（RSS 中的 summary 字段）
        # 注意：RSS 摘要包含前缀信息和 HTML 标签，需要清理
        abstract = entry.get("summary", "")
        # 清理 HTML 标签
        abstract = re.sub(r"<[^>]+>", "", abstract)
        # 清理 arXiv RSS 的前缀（如 "arXiv:2512.11169v1 Announce Type: new Abstract:"）
        abstract = re.sub(
            r"^arXiv:\d+\.\d+v\d+\s+Announce Type:\s*\w+\s*Abstract:\s*",
            "",
            abstract,
            flags=re.IGNORECASE,
        )
        abstract = abstract.replace("\n", " ").strip()

        # 作者列表
        authors = []
        for author in entry.get("authors", []):
            name = author.get("name", "")
            if name:
                authors.append(name)

        # 发布时间
        published_str = entry.get("published", entry.get("updated", ""))
        try:
            published = parsedate_to_datetime(published_str)
        except Exception:
            published = datetime.now(UTC)

        # 分类信息
        categories = [category]
        # RSS 中可能有 tags 字段包含额外分类
        for tag in entry.get("tags", []):
            term = tag.get("term", "")
            if term and term not in categories:
                categories.append(term)

        # 构建 URL
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
        abs_url = f"https://arxiv.org/abs/{arxiv_id}"

        return Paper(
            arxiv_id=arxiv_id,
            title=title,
            authors=authors,
            abstract=abstract,
            published=published,
            updated=published,  # RSS 没有单独的 updated 字段
            categories=categories,
            primary_category=category,
            pdf_url=pdf_url,
            abs_url=abs_url,
            doi=None,
            comment=None,
        )

    except Exception as e:
        logger.warning("RSS entry 解析失败", error=str(e), entry_link=entry.get("link"))
        return None


async def _fetch_from_rss(categories: list[str]) -> list[Paper]:
    """
    从 Atom Feed 获取当天公告的论文（合并请求，性能优化）

    优化策略：
    - 使用 Atom Feed（/atom/）替代 RSS（/rss/）
    - 合并所有分类为单次请求（cs.AI+cs.CV+cs.CL）
    - 避免逐个分类请求导致的长时间等待（某些大分类如 cs.CV 单独请求需要 2-4 分钟）

    Args:
        categories: arXiv 分类列表，如 ["cs.AI", "cs.CL"]

    Returns:
        去重后的论文列表
    """
    all_papers: dict[str, Paper] = {}

    # 合并所有分类为单次请求
    combined_query = "+".join(categories)
    url = f"https://rss.arxiv.org/atom/{combined_query}"

    logger.info(
        "获取 Atom Feed（合并请求）",
        categories=categories,
        url=url,
    )

    try:
        feed = feedparser.parse(url)

        if feed.bozo:
            logger.warning(
                "Atom Feed 解析警告",
                error=str(feed.bozo_exception),
            )

        for entry in feed.entries:
            # Atom feed 的 entry 结构与 RSS 略有不同，但 _rss_entry_to_paper 可以处理
            # 需要从 entry 中提取主分类（使用第一个 tag）
            primary_cat = categories[0]  # 默认
            tags = entry.get("tags", [])
            if tags:
                # 优先选择在用户配置分类中的 tag
                for tag in tags:
                    term = tag.get("term", "")
                    if term in categories:
                        primary_cat = term
                        break

            paper = _rss_entry_to_paper(entry, primary_cat)
            if paper and paper.arxiv_id not in all_papers:
                all_papers[paper.arxiv_id] = paper

        logger.info(
            f"Atom Feed 返回 {len(feed.entries)} 条记录，去重后 {len(all_papers)} 篇",
        )

    except Exception as e:
        logger.error("Atom Feed 获取失败", error=str(e))
        # 回退：逐个分类尝试 RSS
        logger.info("尝试回退到逐个分类 RSS 请求...")
        for cat in categories:
            rss_url = f"https://rss.arxiv.org/rss/{cat}"
            try:
                feed = feedparser.parse(rss_url)
                for entry in feed.entries:
                    paper = _rss_entry_to_paper(entry, cat)
                    if paper and paper.arxiv_id not in all_papers:
                        all_papers[paper.arxiv_id] = paper
                logger.info(f"RSS 回退 {cat}: {len(feed.entries)} 条")
            except Exception as rss_e:
                logger.error(f"RSS 回退 {cat} 失败", error=str(rss_e))
            await asyncio.sleep(0.5)

    return list(all_papers.values())


def _get_time_range(
    range_type: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[datetime, datetime, str | None]:
    """
    计算时间范围 (UTC) - 参考 paperBotV2 设计

    策略说明：
    - today: 昨天 00:00 UTC ~ 当前时刻
    - 3days: 3天前 00:00 UTC ~ 当前时刻
    - week:  7天前 00:00 UTC ~ 当前时刻
    - custom: 用户指定范围

    周末处理：
    - arXiv 周五周六不公告新论文
    - today 模式在周末自动回退到最近的周四公告日

    Returns:
        (start_time, end_time, weekend_note)
    """
    now = datetime.now(UTC)
    weekday = now.weekday()  # 0=周一, 6=周日
    weekend_note = None

    if range_type == "today":
        # 参考 paperBotV2: 昨天 00:00 UTC ~ 当前时刻
        # 但要处理周末情况
        if weekday == 5:  # 周六
            # 周六：回退到周四公告 (周五 00:00 ~ 周六当前)
            # 实际上周五没有新公告，所以回退到周四 00:00 ~ 周六当前
            start = (now - timedelta(days=2)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            weekend_note = (
                "⚠️ 周末提醒：arXiv 周五周六不公告新论文，"
                f"本报告查询 {start.strftime('%Y-%m-%d')} 至今的论文。"
            )
        elif weekday == 6:  # 周日
            # 周日：回退到周四公告
            start = (now - timedelta(days=3)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            weekend_note = (
                "⚠️ 周末提醒：arXiv 周五周六不公告新论文，"
                f"本报告查询 {start.strftime('%Y-%m-%d')} 至今的论文。"
            )
        else:
            # 工作日：昨天 00:00 ~ 当前时刻
            start = (now - timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
        end = now

    elif range_type == "3days":
        start = (now - timedelta(days=3)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end = now

    elif range_type == "week":
        start = (now - timedelta(days=7)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end = now

    elif range_type == "custom":
        if not start_date or not end_date:
            raise ValueError("custom 模式需要 start_date 和 end_date")
        start = datetime.fromisoformat(start_date).replace(tzinfo=UTC)
        end = datetime.fromisoformat(end_date).replace(tzinfo=UTC)
        # 结束日期设为当天 23:59:59
        end = end.replace(hour=23, minute=59, second=59)

    else:
        raise ValueError(f"未知的时间范围类型: {range_type}")

    return start, end, weekend_note


async def _fetch_from_search_api(
    client: arxiv.Client,
    categories: list[str],
    start_time: datetime,
    end_time: datetime,
    max_results: int,
) -> list[Paper]:
    """
    从 Search API 获取论文（用于历史数据查询）

    Args:
        client: arxiv Client
        categories: 分类列表
        start_time: 开始时间
        end_time: 结束时间
        max_results: 最大结果数

    Returns:
        论文列表
    """
    # 构建分类查询
    cat_query = " OR ".join(f"cat:{cat}" for cat in categories)

    # 构建 submittedDate 时间约束
    time_constraint = _build_submitteddate_query(start_time, end_time)
    query = f"({cat_query}) AND {time_constraint}"

    logger.info(
        "使用 Search API 获取论文",
        time_range=(
            f"{start_time.strftime('%Y-%m-%d %H:%M')} ~ "
            f"{end_time.strftime('%Y-%m-%d %H:%M')} UTC"
        ),
        categories=categories,
        max_results=max_results,
        query=query,
    )

    search = arxiv.Search(
        query=query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )

    all_papers: dict[str, Paper] = {}
    fetch_count = 0

    try:
        for result in client.results(search):
            paper = _result_to_paper(result)
            if paper.arxiv_id not in all_papers:
                all_papers[paper.arxiv_id] = paper
                fetch_count += 1

                if fetch_count % 100 == 0:
                    logger.info(f"已获取 {fetch_count} 篇论文...")
                    await asyncio.sleep(0)

        logger.info(f"arXiv Search API 返回 {len(all_papers)} 篇论文")

    except Exception as e:
        logger.error("arXiv Search API 查询失败", error=str(e))
        if all_papers:
            logger.info(f"部分获取成功，已获取 {len(all_papers)} 篇论文")

    return list(all_papers.values())


async def fetch_papers(
    state: dict,
    config: RunnableConfig,
) -> dict:
    """
    从 arXiv 获取论文 - RSS + Search API 混合策略

    数据获取策略：
    - today: 使用 RSS Feed（实时更新，无延迟）
    - 3days/week/custom: 使用 Search API（有历史数据，但有 2-3 天延迟）

    最佳执行时间：美东时间 20:00 之后（UTC 01:00，北京时间 09:00）
    """
    configurable = config.get("configurable", {})
    cfg = configurable.get("cfg")
    reporter: ProgressReporter | None = configurable.get("reporter")

    # 上报进度
    if reporter:
        reporter.report(stage="fetching", progress=10)

    categories = cfg.arxiv.default_categories
    time_range = cfg.time_range

    # 计算时间范围（用于日志和说明）
    start_time, end_time, weekend_note = _get_time_range(
        time_range,
        cfg.start_date,
        cfg.end_date,
    )

    papers_list: list[Paper] = []
    data_source = ""

    # ===== 策略选择 =====
    if time_range == "today":
        # today 模式：使用 RSS Feed 获取当天论文
        now = datetime.now(UTC)
        weekday = now.weekday()

        # 周末检查：RSS 在周六周日为空
        if weekday in (5, 6):  # 周六=5, 周日=6
            logger.info(
                "周末运行：RSS 无数据，回退到 Search API",
                weekday=["周一", "周二", "周三", "周四", "周五", "周六", "周日"][weekday],
            )
            # 周末回退到 Search API 查询最近工作日
            client = arxiv.Client(num_retries=5, delay_seconds=3)
            papers_list = await _fetch_from_search_api(
                client,
                categories,
                start_time,
                end_time,
                cfg.arxiv.max_results_per_search,
            )
            data_source = "Search API (周末回退)"
        else:
            # 工作日：使用 RSS
            logger.info(
                "使用 RSS Feed 获取当天论文",
                categories=categories,
            )
            papers_list = await _fetch_from_rss(categories)
            data_source = "RSS Feed"

            # 如果 RSS 返回空（可能是公告前或服务异常），回退到 Search API
            if not papers_list:
                logger.warning("RSS Feed 返回空，尝试回退到 Search API")
                client = arxiv.Client(num_retries=5, delay_seconds=3)
                papers_list = await _fetch_from_search_api(
                    client,
                    categories,
                    start_time,
                    end_time,
                    cfg.arxiv.max_results_per_search,
                )
                data_source = "Search API (RSS 回退)"

    else:
        # 3days/week/custom 模式：使用 Search API
        logger.info(
            "使用 Search API 获取历史论文",
            time_range=time_range,
            categories=categories,
        )
        client = arxiv.Client(num_retries=5, delay_seconds=3)
        papers_list = await _fetch_from_search_api(
            client,
            categories,
            start_time,
            end_time,
            cfg.arxiv.max_results_per_search,
        )
        data_source = "Search API"

    logger.info(
        "论文获取完成",
        data_source=data_source,
        total=len(papers_list),
    )

    # 上报论文数
    if reporter:
        reporter.report(
            stage="fetching",
            progress=20,
            papers_fetched=len(papers_list),
        )

    # 添加说明
    date_adjustment_note = weekend_note or (
        f"📝 数据来源: {data_source}，"
        f"查询时间范围: {start_time.strftime('%Y-%m-%d')} ~ {end_time.strftime('%Y-%m-%d')}，"
        f"共获取 {len(papers_list)} 篇论文。"
    )

    return {
        "all_papers": papers_list,
        "date_adjustment_note": date_adjustment_note,
    }
