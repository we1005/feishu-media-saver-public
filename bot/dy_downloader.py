"""Douyin download via a_bogus-signed web API (douyin.com/aweme/v1/web/aweme/detail/).

Replaces the iesdouyin.com share-page approach because that endpoint silently
trims image posts to one preview image and strips the live-photo clip mp4.
The signed web API returns the real `aweme_detail` so we can grab:
  - 视频作品 → outer video.play_addr → main mp4
  - 图文作品 → images[i].url_list → all static images
  - 实况 (live photo, aweme_type=68) → 静态图 + images[i].video.play_addr → clip mp4

a_bogus signing is vendored from the Douyin_TikTok_Download_API project (see
bot/_vendor/abogus.py).
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx

from ._vendor.abogus import ABogus
from .crawler import CrawlError, LoginRequiredError

log = logging.getLogger(__name__)

_TIMEOUT = 30.0
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
_DETAIL_URL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"

# BaseRequestModel constants (mirrors crawlers/douyin/web/models.py:BaseRequestModel)
_BASE_PARAMS: dict[str, str] = {
    "device_platform": "webapp",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
    "version_code": "290100",
    "version_name": "29.1.0",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "130.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "130.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "12",
    "device_memory": "8",
    "platform": "PC",
    "downlink": "10",
    "effective_type": "4g",
    "from_user_page": "1",
    "locate_query": "false",
    "need_time_list": "1",
    "pc_libra_divert": "Windows",
    "publish_video_strategy_type": "2",
    "round_trip_time": "0",
    "show_live_replay_strategy": "1",
    "time_list_query": "0",
    "whale_cut_token": "",
    "update_version_code": "170400",
    "msToken": "",
}


async def download(url: str, cookies: str, job_dir: Path) -> list[Path]:
    """Download all media for a Douyin URL. Returns list of downloaded file paths."""
    if not cookies:
        raise LoginRequiredError("dy", "dy 还未登录，需要扫码完成登录。")

    # 解析短链取 aweme_id（用 mobile UA 跟随重定向）
    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={
            "User-Agent": _MOBILE_UA,
            "Cookie": cookies,
            "Referer": "https://www.iesdouyin.com/",
        },
        timeout=_TIMEOUT,
    ) as client:
        aweme_id = await _resolve_aweme_id(client, url)
    if not aweme_id:
        raise CrawlError("无法从抖音链接提取内容 ID，请确认链接有效。")

    # 走 a_bogus 签名的真实 web API
    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={
            "User-Agent": _DESKTOP_UA,
            "Cookie": cookies,
            "Referer": "https://www.douyin.com/",
            "Accept": "application/json, text/plain, */*",
        },
        timeout=_TIMEOUT,
    ) as client:
        detail = await _fetch_detail(client, aweme_id)
        if not detail:
            raise CrawlError("无法获取作品详情，链接可能已失效或 cookie 已过期。")

        job_dir.mkdir(parents=True, exist_ok=True)
        files = await _download_media(client, detail, job_dir)

    if not files:
        raise CrawlError("下载完成但未找到可用媒体文件，该内容可能不含图片/视频。")
    return files


async def _resolve_aweme_id(client: httpx.AsyncClient, url: str) -> str:
    """Follow short-link redirects and pull the 18-19 digit aweme_id."""
    resp = await client.get(url)
    final = str(resp.url)
    for pattern in (r"/share/(?:video|note)/(\d+)", r"/(?:video|note|aweme)/(\d{15,20})", r"\b(\d{18,20})\b"):
        m = re.search(pattern, final)
        if m:
            return m.group(1)
    return ""


async def _fetch_detail(client: httpx.AsyncClient, aweme_id: str) -> dict | None:
    """Hit /aweme/v1/web/aweme/detail/ with a_bogus signature; return aweme_detail dict."""
    params = {**_BASE_PARAMS, "aweme_id": aweme_id}
    a_bogus = ABogus().get_value(params)
    endpoint = f"{_DETAIL_URL}?{urlencode(params)}&a_bogus={a_bogus}"
    resp = await client.get(endpoint)
    if resp.status_code != 200:
        log.warning("dy detail API returned %s for aweme_id=%s", resp.status_code, aweme_id)
        return None
    try:
        body = resp.json()
    except json.JSONDecodeError:
        log.warning("dy detail API returned non-JSON for aweme_id=%s", aweme_id)
        return None
    return body.get("aweme_detail")


async def _download_media(
    client: httpx.AsyncClient,
    detail: dict,
    job_dir: Path,
) -> list[Path]:
    files: list[Path] = []
    aweme_id = detail.get("aweme_id", "unknown")
    images: list[dict] = detail.get("images") or []

    if images:
        # 图文 / 实况
        for idx, img in enumerate(images, 1):
            urls = img.get("url_list") or img.get("download_url_list") or []
            if urls:
                ext = _guess_ext(urls[0]) or ".webp"
                path = job_dir / f"{aweme_id}_img{idx:02d}{ext}"
                if await _stream_to_file(client, urls, path):
                    files.append(path)
            # 实况：每张图自带的 video.play_addr.url_list 是 clip mp4
            play_addr = (img.get("video") or {}).get("play_addr") or {}
            clip_urls = [u for u in (play_addr.get("url_list") or []) if "mp3" not in u.lower()]
            if clip_urls:
                path = job_dir / f"{aweme_id}_clip{idx:02d}.mp4"
                if await _stream_to_file(client, clip_urls, path):
                    files.append(path)
    else:
        # 纯视频。从 video.bit_rate 多档里挑「像素最大、码率次之」的版本：
        # 抖音同一作品有 H.264/H.265 × 540p/720p × 多档码率共 ~10 个变体，
        # `width * height` 越大物理像素越多（看着更"清晰"），同等分辨率下取最高码率。
        video = detail.get("video") or {}
        bit_rate = video.get("bit_rate") or []
        play_addr = video.get("play_addr") or {}
        if bit_rate:
            def _score(b: dict) -> tuple[int, int]:
                pa = b.get("play_addr") or {}
                w = pa.get("width") or 0
                h = pa.get("height") or 0
                return (w * h, b.get("bit_rate") or 0)
            best = max(bit_rate, key=_score)
            play_addr = best.get("play_addr") or play_addr
        urls = play_addr.get("url_list") or []
        if urls:
            path = job_dir / f"{aweme_id}.mp4"
            if await _stream_to_file(client, urls, path):
                files.append(path)

    return files


async def _stream_to_file(client: httpx.AsyncClient, urls: list[str], path: Path) -> bool:
    """Try each URL until one streams successfully to path. Returns True on success."""
    for url in urls:
        try:
            async with client.stream("GET", url) as resp:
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
    p = urlparse(url).path.lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov"):
        if ext in p:
            return ext
    return ""
