"""Runtime configuration loaded from environment / .env."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
MEDIACRAWLER_DIR = REPO_ROOT / "MediaCrawler-main"

load_dotenv(REPO_ROOT / "bot" / ".env")
load_dotenv(REPO_ROOT / ".env")  # fallback


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required env var: {name}. See bot/.env.example.")
    return value


@dataclass(frozen=True)
class Settings:
    app_id: str
    app_secret: str
    drive_folder_token: str
    cookies: dict[str, str]
    download_root: Path
    job_timeout_seconds: int
    log_level: str
    xhs_backend: str  # "xhs_downloader" or "mediacrawler"
    dy_backend: str   # "dy_downloader" or "mediacrawler"
    bili_backend: str  # "yutto" or "mediacrawler"
    mediacrawler_fallback: bool  # 主后端 (xhs/dy/wb/bili) 失败时自动重试 MediaCrawler


def load() -> Settings:
    download_root = Path(os.getenv("DOWNLOAD_ROOT", "tmp")).expanduser()
    if not download_root.is_absolute():
        download_root = REPO_ROOT / download_root
    download_root.mkdir(parents=True, exist_ok=True)
    return Settings(
        app_id=_require("FEISHU_APP_ID"),
        app_secret=_require("FEISHU_APP_SECRET"),
        drive_folder_token=os.getenv("FEISHU_DRIVE_FOLDER_TOKEN", ""),
        cookies={
            "xhs":  os.getenv("COOKIES_XHS", ""),
            "dy":   os.getenv("COOKIES_DY", ""),
            "bili": os.getenv("COOKIES_BILI", ""),
            "wb":   os.getenv("COOKIES_WB", ""),
        },
        download_root=download_root,
        job_timeout_seconds=int(os.getenv("JOB_TIMEOUT_SECONDS", "300")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        xhs_backend=os.getenv("XHS_BACKEND", "xhs_downloader"),
        dy_backend=os.getenv("DY_BACKEND", "dy_downloader"),
        bili_backend=os.getenv("BILI_BACKEND", "yutto"),
        # 默认 false：MediaCrawler 在 headless cookie-login 模式下基本跑不通（详见
        # 只有cookie为什么不行-a_bogus.md），需要用户启用 CDP Chrome 才有意义。
        mediacrawler_fallback=os.getenv("MEDIACRAWLER_FALLBACK", "false").lower() in {"1", "true", "yes", "on"},
    )


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
