"""Canonical academic majors maintained by the school system."""

CANONICAL_MAJOR_NAMES = (
    "大数据技术",
    "动漫制作技术",
    "计算机网络技术",
    "人工智能技术应用",
    "软件技术",
    "数字媒体技术",
)


def normalize_major_name(value: str) -> str:
    return " ".join(str(value).strip().casefold().split())
