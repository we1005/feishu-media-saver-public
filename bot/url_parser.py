"""Detect supported media platform from a raw URL string."""
from __future__ import annotations

import re
from dataclasses import dataclass

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("xhs",  re.compile(r"(xiaohongshu\.com/(explore|discovery/item)/|xhslink\.com/)", re.I)),
    ("dy",   re.compile(r"(douyin\.com/(video|note)/|v\.douyin\.com/|iesdouyin\.com/)", re.I)),
    ("bili", re.compile(r"(bilibili\.com/video/|b23\.tv/)", re.I)),
    ("wb",   re.compile(r"(weibo\.com/[^/]+/[A-Za-z0-9]+|m\.weibo\.cn/detail/|weibo\.cn/[^/]+/)", re.I)),
]

_URL_RE = re.compile(r"https?://[^\s　]+", re.I)


class UnsupportedURL(ValueError):
    pass


@dataclass(frozen=True)
class ParsedURL:
    platform: str
    url: str


def extract_first_url(text: str) -> str | None:
    m = _URL_RE.search(text or "")
    return m.group(0).rstrip(".,)】]") if m else None


def parse(url: str) -> ParsedURL:
    for platform, pattern in _PATTERNS:
        if pattern.search(url):
            return ParsedURL(platform=platform, url=url)
    raise UnsupportedURL(f"暂不支持的平台链接: {url}")
