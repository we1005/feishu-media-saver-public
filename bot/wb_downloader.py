"""Standalone weibo media downloader.

Downloads images / videos / live-photos from a single weibo post URL using
the same API endpoints as weibo-crawler-master but without instantiating that
project's heavy Weibo class (which calls sys.exit() on bad config).

Required cookie: SUB (and optionally SUBP, XSRF-TOKEN).
Verify login:    GET https://m.weibo.cn/api/config → data.login == true
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

from .crawler import LoginRequiredError

log = logging.getLogger(__name__)

# --- URL parsing ---------------------------------------------------------------

_MID_RE = re.compile(
    r"(?:weibo\.com/[^/?#]+/|m\.weibo\.cn/detail/|weibo\.cn/[^/?#]+/)([A-Za-z0-9]+)",
    re.I,
)


def extract_mid(url: str) -> str:
    """Return the weibo post ID (mid) from a URL."""
    m = _MID_RE.search(url)
    if m:
        return m.group(1)
    # fallback: last non-empty path segment
    path = urlparse(url).path.rstrip("/")
    last = path.rsplit("/", 1)[-1]
    if last:
        return last
    raise ValueError(f"Cannot extract weibo mid from URL: {url}")


# --- HTTP session --------------------------------------------------------------

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.weibo.cn/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _make_session(cookie_str: str) -> requests.Session:
    s = requests.Session()
    s.mount("https://", HTTPAdapter(max_retries=2))
    # Parse cookie string into a dict
    for pair in cookie_str.split(";"):
        pair = pair.strip()
        if "=" in pair:
            k, _, v = pair.partition("=")
            s.cookies.set(k.strip(), v.strip(), domain=".weibo.cn")
            s.cookies.set(k.strip(), v.strip(), domain=".weibo.com")
    return s


# --- Login verification -------------------------------------------------------

def verify_login(cookie_str: str) -> bool:
    """Return True if the cookie grants a valid logged-in session."""
    try:
        s = _make_session(cookie_str)
        r = s.get(
            "https://m.weibo.cn/api/config",
            headers=_HEADERS, timeout=8, verify=False,
        )
        data = r.json()
        return bool(data.get("data", {}).get("login"))
    except Exception:
        return False


# --- Post fetching ------------------------------------------------------------

def _fetch_post(session: requests.Session, mid: str) -> dict[str, Any]:
    """Fetch a weibo post's raw info dict via m.weibo.cn/detail/<mid>."""
    url = f"https://m.weibo.cn/detail/{mid}"
    for attempt in range(3):
        try:
            resp = session.get(url, headers=_HEADERS, timeout=15, verify=False)
            resp.raise_for_status()
            html = resp.text
            # MediaCrawler / weibo-crawler shared trick: slice out the status JSON
            start = html.find('"status":')
            if start == -1:
                raise ValueError("'status' key not found — post may require login or not exist")
            html = html[start:]
            html = html[: html.rfind('"call"')]
            html = html[: html.rfind(",")]
            js = json.loads("{" + html + "}", strict=False)
            info = js.get("status")
            if info:
                return info
        except (json.JSONDecodeError, ValueError) as e:
            log.warning("parse attempt %d failed: %s", attempt + 1, e)
            time.sleep(1)
        except Exception as e:
            log.warning("fetch attempt %d failed: %s", attempt + 1, e)
            time.sleep(2)
    raise RuntimeError(f"Failed to fetch weibo post {mid} after 3 attempts")


# --- Media URL extraction (mirrors weibo-crawler logic) -----------------------

def _get_pics(info: dict) -> list[str]:
    urls = []
    for pic in info.get("pics", []) or []:
        if not isinstance(pic, dict):
            continue
        if pic.get("type") == "video":
            continue
        large = pic.get("large", {})
        url = large.get("url", "")
        if url:
            url = re.sub(r"/(mw\d+|bmiddle|thumb\d+|orj\d+|woriginal)/", "/large/", url)
            urls.append(url)
    return urls


def _get_video_url(info: dict) -> list[str]:
    urls = []
    # Multi-video: some pics entries have videoSrc
    for pic in info.get("pics", []) or []:
        if isinstance(pic, dict) and pic.get("videoSrc"):
            urls.append(pic["videoSrc"])
    if urls:
        return urls
    # Single video in page_info
    page_info = info.get("page_info") or {}
    if page_info.get("type") == "video":
        mp = page_info.get("media_info", {}) or {}
        for key in ("mp4_720p_mp4", "mp4_hd_url", "mp4_sd_url", "stream_url_hd", "stream_url"):
            v = mp.get(key)
            if v:
                return [v]
        urls_obj = mp.get("urls", {}) or {}
        for v in urls_obj.values():
            if v:
                return [v]
    return []


def _get_live_photos(info: dict) -> list[str]:
    return list(info.get("live_photo", []) or [])


# --- Downloading --------------------------------------------------------------

def _download_file(session: requests.Session, url: str, dest: Path) -> bool:
    """Download url → dest. Returns True on success."""
    for attempt in range(3):
        try:
            r = session.get(url, headers=_HEADERS, timeout=(8, 60), stream=True, verify=False)
            r.raise_for_status()
            data = b"".join(r.iter_content(65536))
            if not data:
                log.warning("empty download: %s", url)
                return False
            dest.write_bytes(data)
            return True
        except Exception as e:
            log.warning("download attempt %d failed %s: %s", attempt + 1, url[:80], e)
            time.sleep(2 ** attempt)
    return False


def _ext_from_url(url: str, fallback: str = ".jpg") -> str:
    path = url.split("?")[0]
    _, ext = path.rsplit(".", 1) if "." in path else ("", "")
    ext = ext.lower()
    if ext in {"jpg", "jpeg", "png", "webp", "gif", "mp4", "mov"}:
        return f".{ext}"
    return fallback


# --- Public API ---------------------------------------------------------------

def download(url: str, cookie_str: str, job_dir: Path) -> list[Path]:
    """Download all media from a single weibo URL into job_dir.

    Raises LoginRequiredError if the cookie is invalid/expired.
    Returns list of downloaded file paths.
    """
    if not cookie_str:
        raise LoginRequiredError("wb", "微博还未登录，需要先设置 SUB cookie。")

    session = _make_session(cookie_str)

    # Pre-flight login check
    if not verify_login(cookie_str):
        raise LoginRequiredError("wb", "微博 cookie 已失效，需要重新登录。")

    mid = extract_mid(url)
    log.info("[wb] fetching post mid=%s", mid)
    info = _fetch_post(session, mid)

    img_dir = job_dir / "wb" / "images"
    vid_dir = job_dir / "wb" / "videos"
    img_dir.mkdir(parents=True, exist_ok=True)
    vid_dir.mkdir(parents=True, exist_ok=True)

    created_at = info.get("created_at", "")[:10].replace("-", "") or "unknown"
    downloaded: list[Path] = []

    # Images
    for i, pic_url in enumerate(_get_pics(info), 1):
        ext = _ext_from_url(pic_url, ".jpg")
        dest = img_dir / f"{created_at}_{mid}_{i}{ext}"
        if _download_file(session, pic_url, dest):
            downloaded.append(dest)
            log.info("[wb] image %d → %s", i, dest.name)

    # Videos
    for i, vid_url in enumerate(_get_video_url(info), 1):
        ext = _ext_from_url(vid_url, ".mp4")
        dest = vid_dir / f"{created_at}_{mid}_vid{i}{ext}"
        if _download_file(session, vid_url, dest):
            downloaded.append(dest)
            log.info("[wb] video %d → %s", i, dest.name)

    # Live photos (also mp4)
    for i, lp_url in enumerate(_get_live_photos(info), 1):
        ext = _ext_from_url(lp_url, ".mp4")
        dest = vid_dir / f"{created_at}_{mid}_live{i}{ext}"
        if _download_file(session, lp_url, dest):
            downloaded.append(dest)
            log.info("[wb] live_photo %d → %s", i, dest.name)

    return downloaded
