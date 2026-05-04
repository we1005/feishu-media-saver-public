"""Async wrapper around MediaCrawler's CLI (xhs/dy/bili) and wb_downloader (wb)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import signal
import uuid
from pathlib import Path

from . import cookie_store
from .config import MEDIACRAWLER_DIR, Settings

log = logging.getLogger(__name__)


class CrawlError(RuntimeError):
    pass


class LoginRequiredError(CrawlError):
    """Raised when MediaCrawler output indicates the saved cookie is invalid/expired."""

    def __init__(self, platform: str, hint: str) -> None:
        super().__init__(hint)
        self.platform = platform


_PLATFORM_MEDIA_SUBDIRS: dict[str, tuple[str, ...]] = {
    "xhs":  ("xhs/images", "xhs/videos"),
    "dy":   ("douyin/images", "douyin/videos"),
    "bili": ("bili/images", "bili/videos"),
}

_LOGIN_FAILURE_PATTERNS = [
    re.compile(r"未登录|请登录|登录失效|登录失败|登录过期|login\s*failed|not\s*log(ged)?\s*in|login\s*required|login\s*expired|登录\s*expired", re.I),
    re.compile(r"\bweb_session\b.*(invalid|expire|失效|过期)", re.I),
    re.compile(r"\bSESSDATA\b.*(invalid|expire|失效|过期)", re.I),
    re.compile(r"\bLOGIN_STATUS\b.*(invalid|expire|失效|过期)", re.I),
    re.compile(r"\b40[13]\b"),
    re.compile(r"sign\s*error|签名错误|verification\s*failed", re.I),
]

# Douyin returns empty API response body when a_bogus signing is stale or IP is
# rate-limited.  MediaCrawler logs "account blocked" in that case.
_ACCOUNT_BLOCKED_PATTERN = re.compile(r"account\s*blocked|request\s*params\s*incrr", re.I)


def _looks_like_login_failure(output: str) -> bool:
    for p in _LOGIN_FAILURE_PATTERNS:
        if p.search(output):
            return True
    return False


def _looks_like_account_blocked(output: str) -> bool:
    return bool(_ACCOUNT_BLOCKED_PATTERN.search(output))


async def crawl(platform: str, url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Download media from a single URL. Returns (job_dir, downloaded_files)."""
    if platform == "wb":
        return await _try_with_fallback(_crawl_weibo, "wb", url, settings)
    if platform == "xhs" and settings.xhs_backend == "xhs_downloader":
        return await _try_with_fallback(_crawl_xhs_downloader, "xhs", url, settings)
    if platform == "dy" and settings.dy_backend == "dy_downloader":
        return await _try_with_fallback(_crawl_dy_downloader, "dy", url, settings)
    if platform == "bili" and settings.bili_backend == "yutto":
        return await _try_with_fallback(_crawl_yutto, "bili", url, settings)
    return await _crawl_mediacrawler(platform, url, settings)


async def _try_with_fallback(
    primary_fn,
    platform: str,
    url: str,
    settings: Settings,
) -> tuple[Path, list[Path]]:
    """Run a primary backend; on CrawlError fall back to MediaCrawler subprocess.

    LoginRequiredError is NOT caught — cookie problems are usually shared between
    backends (cookie_store reads the same files), so retrying via MediaCrawler
    would just hit the same error and waste a Playwright launch.
    """
    try:
        return await primary_fn(url, settings)
    except LoginRequiredError:
        raise
    except CrawlError as primary_err:
        if not settings.mediacrawler_fallback:
            raise
        if not MEDIACRAWLER_DIR.exists():
            log.warning(
                "primary %s failed (%s); MediaCrawler fallback unavailable: dir missing %s",
                platform, primary_err, MEDIACRAWLER_DIR,
            )
            raise
        log.warning(
            "primary %s backend failed: %s — falling back to MediaCrawler", platform, primary_err,
        )
        try:
            return await _crawl_mediacrawler(platform, url, settings)
        except (CrawlError, LoginRequiredError) as fallback_err:
            # Surface both errors so the user can see what each path tried.
            raise CrawlError(
                f"主后端 ({platform}) 失败: {primary_err}\n"
                f"MediaCrawler 兜底也失败: {fallback_err}"
            ) from fallback_err


async def _crawl_weibo(url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Use wb_downloader (pure-requests, no browser) for weibo."""
    from . import wb_downloader  # local import avoids loading requests at startup

    cookies = cookie_store.load("wb") or settings.cookies.get("wb", "")
    job_id = uuid.uuid4().hex[:12]
    job_dir = settings.download_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        files = await asyncio.to_thread(wb_downloader.download, url, cookies, job_dir)
    except LoginRequiredError:
        raise
    except Exception as e:
        raise CrawlError(f"微博下载失败: {e}") from e
    if not files:
        raise CrawlError("下载完成但未找到媒体文件，该微博可能不含图片/视频或已删除。")
    return job_dir, files


async def _crawl_xhs_downloader(url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Use XHS-Downloader (pure httpx, no browser) for xiaohongshu."""
    from . import xhs_downloader

    cookies = cookie_store.load("xhs") or settings.cookies.get("xhs", "")
    job_id = uuid.uuid4().hex[:12]
    job_dir = settings.download_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        files = await xhs_downloader.download(url, cookies, job_dir)
    except LoginRequiredError:
        raise
    except Exception as e:
        raise CrawlError(f"XHS 下载失败: {e}") from e
    return job_dir, files


async def _crawl_dy_downloader(url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Use dy_downloader (pure httpx, no browser) for Douyin."""
    from . import dy_downloader

    cookies = cookie_store.load("dy") or settings.cookies.get("dy", "")
    job_id = uuid.uuid4().hex[:12]
    job_dir = settings.download_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        files = await dy_downloader.download(url, cookies, job_dir)
    except LoginRequiredError:
        raise
    except Exception as e:
        raise CrawlError(f"抖音下载失败: {e}") from e
    return job_dir, files


async def _crawl_yutto(url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Use yutto subprocess (pure HTTP wbi-signed, no browser) for Bilibili."""
    from . import bili_downloader

    cookies = cookie_store.load("bili") or settings.cookies.get("bili", "")
    job_id = uuid.uuid4().hex[:12]
    job_dir = settings.download_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        files = await bili_downloader.download(url, cookies, job_dir)
    except LoginRequiredError:
        raise
    except Exception as e:
        raise CrawlError(f"Bilibili 下载失败: {e}") from e
    return job_dir, files


async def _crawl_mediacrawler(platform: str, url: str, settings: Settings) -> tuple[Path, list[Path]]:
    """Run MediaCrawler via subprocess for xhs/dy/bili."""
    cookies = cookie_store.load(platform) or settings.cookies.get(platform, "")
    if not cookies:
        # No cookie at all — same UX as expired cookie.
        raise LoginRequiredError(
            platform,
            f"{platform} 还未登录，需要扫码完成首次登录。",
        )

    job_id = uuid.uuid4().hex[:12]
    job_dir = settings.download_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "uv", "run", "python", "-m", "_run_crawler",
        "--platform", platform,
        "--lt", "cookie",
        "--type", "detail",
        "--cookies", cookies,
        "--specified_id", url,
        "--save_data_path", str(job_dir),
        "--save_data_option", "jsonl",
        "--get_comment", "false",
        "--get_sub_comment", "false",
        "--headless", "true",
    ]
    env = {"PYTHONPATH": str(Path(__file__).resolve().parent)}

    log.info("starting crawl job_id=%s platform=%s url=%s", job_id, platform, url)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(MEDIACRAWLER_DIR),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**_inherit_env(), **env},
        start_new_session=True,  # own process group so killpg kills browser children too
    )
    try:
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=settings.job_timeout_seconds,
        )
    except asyncio.TimeoutError:
        # Kill entire process group (MediaCrawler + Playwright + Chromium).
        # Without this, orphan grandchildren hold the stdout pipe open and
        # proc.wait() blocks until they die naturally (~2 min).
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            proc.kill()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        raise CrawlError(f"下载超时 ({settings.job_timeout_seconds}s)") from None

    output = (stdout or b"").decode("utf-8", "replace")

    if proc.returncode != 0:
        tail = output[-2000:]
        log.error("crawler exited rc=%s tail=%s", proc.returncode, tail)
        if _looks_like_login_failure(output):
            raise LoginRequiredError(
                platform,
                f"{platform} cookie 已失效，需要重新扫码登录。",
            )
        raise CrawlError(
            f"MediaCrawler 退出码 {proc.returncode}。\n末尾日志:\n{tail[-500:]}"
        )

    files = _collect(job_dir, platform)
    if not files:
        # Process exited 0 but produced nothing — could still be an auth issue
        # the platform handled gracefully.
        if _looks_like_account_blocked(output):
            raise CrawlError(
                "抖音请求被拦截 (account blocked)，可能是 IP 频率限制或签名过期，请稍后重试。"
            )
        if _looks_like_login_failure(output):
            raise LoginRequiredError(
                platform,
                f"{platform} cookie 可能已失效，需要重新扫码。",
            )
        log.warning("no media in %s", job_dir)
        raise CrawlError("下载完成但未找到媒体文件，链接可能不含可下载资源。")
    return job_dir, files


def _collect(job_dir: Path, platform: str) -> list[Path]:
    out: list[Path] = []
    for sub in _PLATFORM_MEDIA_SUBDIRS.get(platform, ()):
        d = job_dir / sub
        if not d.exists():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".m4v"}:
                out.append(p)
    return out


def cleanup(job_dir: Path) -> None:
    try:
        shutil.rmtree(job_dir, ignore_errors=True)
    except Exception:
        log.exception("cleanup failed: %s", job_dir)


def _inherit_env() -> dict[str, str]:
    import os
    return {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
