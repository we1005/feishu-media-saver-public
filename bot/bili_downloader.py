"""Bilibili download via yutto subprocess.

yutto (https://github.com/yutto-dev/yutto) 是 B 站专项下载工具：
  - 纯 HTTP，自己实现 wbi/w_rid 签名（与我们 dy_downloader 借 vendored a_bogus 同套路）
  - 零浏览器依赖
  - 内置 ffmpeg 合并 DASH 音视频流
  - 顺带导出弹幕 (ASS) 和字幕 (SRT)

我们用 subprocess 调它的 CLI（`yutto-2.2.0/.venv/bin/yutto`），output 收集到 job_dir。
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from .config import REPO_ROOT
from .crawler import CrawlError, LoginRequiredError

log = logging.getLogger(__name__)

YUTTO_DIR = REPO_ROOT / "yutto-2.2.0"
YUTTO_BIN = YUTTO_DIR / ".venv" / "bin" / "yutto"

_LOGIN_FAIL_PATTERNS = [
    re.compile(r"SESSDATA.*invalid|SESSDATA.*expire|登录.*失效|登录.*过期", re.I),
    re.compile(r"会员专享|需要大会员", re.I),
    re.compile(r"\b40[13]\b"),
]

_TIMEOUT_SECONDS = 300

# yutto 自动产出的文件后缀；mp4/m4v 是视频，jpg/png 是封面
_MEDIA_EXTS = {".mp4", ".mov", ".m4v", ".jpg", ".jpeg", ".png", ".webp"}


async def download(url: str, cookies: str, job_dir: Path) -> list[Path]:
    """Download a Bilibili video via yutto. Returns list of media file paths."""
    if not YUTTO_BIN.exists():
        raise CrawlError(
            f"yutto 未安装：{YUTTO_BIN} 不存在。"
            f"请在 {YUTTO_DIR} 下运行 `uv sync` 初始化 yutto 自己的 venv。"
        )

    if not cookies:
        # B 站游客模式只能 720P，1080P+ 需要登录。我们要求 cookie 来保证质量。
        raise LoginRequiredError("bili", "bili 还未登录，需要扫码完成首次登录。")

    job_dir.mkdir(parents=True, exist_ok=True)

    # yutto 1.x 推荐 --auth="完整 cookie 串"；旧版 --sessdata 已 deprecated（仍可用但有 warn）。
    cmd = [
        str(YUTTO_BIN),
        "-d", str(job_dir),
        "--auth", cookies,
        url,
    ]
    log.info("running yutto on %s → %s", url, job_dir)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        proc.kill()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass
        raise CrawlError(f"yutto 下载超时 ({_TIMEOUT_SECONDS}s)") from None

    output = (stdout or b"").decode("utf-8", "replace")

    if proc.returncode != 0:
        tail = output[-2000:]
        log.error("yutto exited rc=%s tail=%s", proc.returncode, tail[-500:])
        if any(p.search(output) for p in _LOGIN_FAIL_PATTERNS):
            raise LoginRequiredError("bili", "bilibili cookie 已失效，需要重新登录。")
        raise CrawlError(f"yutto 退出码 {proc.returncode}\n{tail[-400:]}")

    files = _collect(job_dir)
    if not files:
        if any(p.search(output) for p in _LOGIN_FAIL_PATTERNS):
            raise LoginRequiredError("bili", "bilibili 内容受限，可能 cookie 失效或需要大会员。")
        raise CrawlError("下载完成但未找到媒体文件，链接可能已失效。")
    return files


def _collect(job_dir: Path) -> list[Path]:
    out: list[Path] = []
    for p in sorted(job_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in _MEDIA_EXTS:
            out.append(p)
    return out
