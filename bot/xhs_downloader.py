"""XHS download via direct import of XHS-Downloader-master (no subprocess/Playwright)."""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from .config import REPO_ROOT
from .crawler import CrawlError, LoginRequiredError

log = logging.getLogger(__name__)

XHS_DOWNLOADER_DIR = REPO_ROOT / "XHS-Downloader-master"

# Serialize all XHS downloads: the XHS class uses a singleton pattern and is
# not safe for concurrent calls with different settings.
_lock = asyncio.Lock()


def _ensure_on_path() -> None:
    p = str(XHS_DOWNLOADER_DIR)
    if p not in sys.path:
        sys.path.insert(0, p)


async def download(url: str, cookie: str, job_dir: Path) -> list[Path]:
    """Download a single XHS note. Returns list of downloaded file paths."""
    if not cookie:
        raise LoginRequiredError("xhs", "xhs 还未登录，需要扫码完成首次登录。")

    _ensure_on_path()

    async with _lock:
        try:
            from source.application.app import XHS  # type: ignore[import]
        except ImportError as e:
            raise CrawlError(f"无法导入 XHS-Downloader: {e}") from e

        # Reset singleton so new settings (cookie, paths) take effect.
        XHS._XHS__INSTANCE = None  # type: ignore[attr-defined]

        job_dir.mkdir(parents=True, exist_ok=True)

        try:
            async with XHS(
                work_path=str(job_dir),
                folder_name="xhs",
                cookie=cookie,
                image_download=True,
                video_download=True,
                live_download=True,
                author_archive=False,
                folder_mode=False,
                download_record=False,
                record_data=False,
            ) as xhs:
                results = await xhs.extract(url, download=True, data=False)
        except LoginRequiredError:
            raise
        except CrawlError:
            raise
        except Exception as e:
            raise CrawlError(f"XHS-Downloader 出错: {e}") from e

    # results is a list of dicts (one per note URL); empty dict means failure.
    if not results or all(not r for r in results):
        # Empty data typically means the cookie is expired or the note is private.
        raise LoginRequiredError(
            "xhs",
            "xhs cookie 已失效或内容不可访问，请重新扫码登录。",
        )

    files = _collect(job_dir)
    if not files:
        raise CrawlError("下载完成但未找到媒体文件，链接可能不含可下载资源。")
    return files


def _collect(job_dir: Path) -> list[Path]:
    out: list[Path] = []
    xhs_dir = job_dir / "xhs"
    if not xhs_dir.exists():
        return out
    for p in sorted(xhs_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in {
            ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".m4v",
        }:
            out.append(p)
    return out
