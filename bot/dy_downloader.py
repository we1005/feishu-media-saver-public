"""Douyin download via iesdouyin.com share page (no Playwright, no a_bogus signing).

MediaCrawler's Douyin backend requires a_bogus API signing that breaks whenever
Douyin updates their obfuscation. This module fetches the public share page
(iesdouyin.com/share/video/{id}/ or /share/note/{id}/) which embeds the full
aweme JSON in window._ROUTER_DATA, then downloads video/images directly.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .crawler import CrawlError, LoginRequiredError

log = logging.getLogger(__name__)

_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_TIMEOUT = 30.0


async def download(url: str, cookies: str, job_dir: Path) -> list[Path]:
    """Download Douyin media from a short or full URL. Returns downloaded files."""
    if not cookies:
        raise LoginRequiredError("dy", "dy 还未登录，需要重新扫码完成登录。")

    headers = {
        "User-Agent": _MOBILE_UA,
        "Cookie": cookies,
        "Referer": "https://www.iesdouyin.com/",
    }

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers=headers,
        timeout=_TIMEOUT,
    ) as client:
        aweme_id, share_type = await _resolve(client, url)
        if not aweme_id:
            raise CrawlError("无法从抖音链接提取内容 ID，请确认链接有效。")

        item = await _fetch_item(client, aweme_id, share_type)
        if not item:
            raise CrawlError("无法从分享页面获取媒体信息，链接可能已失效或内容已删除。")

        job_dir.mkdir(parents=True, exist_ok=True)
        files = await _download_item(client, item, job_dir, headers)

    if not files:
        raise CrawlError("下载完成但未找到可用媒体文件，该内容可能不含图片/视频。")
    return files


async def _resolve(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
    """Follow redirects and extract (aweme_id, share_type)."""
    resp = await client.get(url)
    final = str(resp.url)

    m = re.search(r"/share/(video|note)/(\d+)", final)
    if m:
        return m.group(2), m.group(1)

    # Some short links resolve to www.douyin.com/video/{id} or similar
    m = re.search(r"/(?:video|note|aweme)/(\d{15,20})", final)
    if m:
        aweme_id = m.group(1)
        share_type = "video"
        return aweme_id, share_type

    # Try to get aweme_id from any 18-20 digit sequence
    m = re.search(r"\b(\d{18,20})\b", final)
    if m:
        return m.group(1), "video"

    return "", "video"


async def _fetch_item(
    client: httpx.AsyncClient, aweme_id: str, share_type: str
) -> dict | None:
    """Fetch the iesdouyin.com share page and extract the aweme item dict."""
    page_url = f"https://www.iesdouyin.com/share/{share_type}/{aweme_id}/"
    resp = await client.get(page_url)
    item = _parse_item(resp.text, aweme_id)
    if item:
        return item
    # Fallback: try the other share type
    alt_type = "note" if share_type == "video" else "video"
    page_url = f"https://www.iesdouyin.com/share/{alt_type}/{aweme_id}/"
    resp = await client.get(page_url)
    return _parse_item(resp.text, aweme_id)


def _parse_item(html: str, aweme_id: str = "") -> dict | None:
    """Parse window._ROUTER_DATA from the share page HTML and return the aweme item."""
    m = re.search(r"window\._ROUTER_DATA\s*=\s*\{", html)
    if not m:
        return None
    start = m.start() + len("window._ROUTER_DATA = ")
    depth = 0
    for i, c in enumerate(html[start:]):
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                json_str = html[start : start + i + 1]
                break
    else:
        return None

    try:
        data = json.loads(json_str)
    except json.JSONDecodeError:
        return None

    item_list = _find_key(data, "item_list")
    if not item_list:
        return None

    if aweme_id:
        for item in item_list:
            if str(item.get("aweme_id")) == aweme_id:
                return item

    return item_list[0] if item_list else None


def _find_key(d: object, key: str) -> object:
    if isinstance(d, dict):
        if key in d:
            return d[key]
        for v in d.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(d, list):
        for v in d:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


async def _download_item(
    client: httpx.AsyncClient,
    item: dict,
    job_dir: Path,
    headers: dict,
) -> list[Path]:
    files: list[Path] = []
    aweme_id = item.get("aweme_id", "unknown")

    images: list[dict] = item.get("images") or []
    video: dict = item.get("video") or {}

    if images:
        for idx, img in enumerate(images):
            # Prefer url_list (higher quality, no watermark) over download_url_list
            urls = img.get("url_list") or img.get("download_url_list") or []
            if not urls:
                continue
            ext = _guess_ext(urls[0])
            path = job_dir / f"{aweme_id}_img{idx + 1:03d}{ext}"
            if await _download_file(client, urls, path, headers):
                files.append(path)
    else:
        # Pure video post
        play_addr = video.get("play_addr") or {}
        bit_rate = video.get("bit_rate") or []
        # Prefer the highest-quality bit_rate entry (last = highest quality in MediaCrawler convention)
        if bit_rate:
            best = max(bit_rate, key=lambda b: b.get("bit_rate", 0))
            play_addr = best.get("play_addr") or play_addr

        urls = play_addr.get("url_list") or []
        if urls:
            path = job_dir / f"{aweme_id}.mp4"
            if await _download_file(client, urls, path, headers):
                files.append(path)

    # For live-photo posts (aweme_type 68+), the video field holds the clip
    if images and video:
        play_addr = video.get("play_addr") or {}
        clip_urls = play_addr.get("url_list") or []
        # Skip background-music entries (playwm wrapping an mp3)
        clip_urls = [u for u in clip_urls if "mp3" not in u]
        if clip_urls:
            path = job_dir / f"{aweme_id}_clip.mp4"
            if await _download_file(client, clip_urls, path, headers):
                files.append(path)

    return files


async def _download_file(
    client: httpx.AsyncClient,
    urls: list[str],
    path: Path,
    headers: dict,
) -> bool:
    """Try each URL until one succeeds. Returns True on success."""
    for url in urls:
        try:
            async with client.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                with open(path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
            if path.stat().st_size > 0:
                return True
            path.unlink(missing_ok=True)
        except Exception as e:
            log.debug("download failed url=%s err=%s", url, e)
            path.unlink(missing_ok=True)
    return False


def _guess_ext(url: str) -> str:
    path_part = urlparse(url).path.lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov"):
        if ext in path_part:
            return ext
    return ".webp"
