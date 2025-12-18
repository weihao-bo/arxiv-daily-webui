"""时间工具 (UTC)"""
from __future__ import annotations

from datetime import UTC, datetime

# arXiv API 最佳查询时间说明：
# - 最佳查询时间：美东时间午夜之后 (UTC 05:00, 北京时间 13:00)
# - 论文公告：周日到周四，周五周六不公告
# - submittedDate 格式：YYYYMMDDHHMM (GMT)
#
# 参考来源：
# - https://info.arxiv.org/help/api/user-manual.html
# - "For best results, we usually suggest if you're trying to harvest
#    new papers that you do so after midnight Eastern USA time"

# 建议的每日执行时间 (北京时间)
RECOMMENDED_EXECUTION_TIME_BEIJING = "13:00-14:00"

# 对应的 UTC 时间
RECOMMENDED_EXECUTION_HOUR_UTC = 5  # UTC 05:00


def format_datetime(dt: datetime) -> str:
    """格式化为 ISO 8601 UTC 时间"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()
