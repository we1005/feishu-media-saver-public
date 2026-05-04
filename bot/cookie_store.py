"""Per-platform cookie persistence.

Layout:
    bot/auth/<platform>/cookies.txt          # MediaCrawler-format: "k1=v1; k2=v2"
    bot/auth/<platform>/browser_data/        # Playwright user-data dir (login session)

Read precedence: cookies.txt → env COOKIES_<PLATFORM> → empty.
"""
from __future__ import annotations

import os
from pathlib import Path

from .config import REPO_ROOT

AUTH_DIR = REPO_ROOT / "bot" / "auth"


def _platform_dir(platform: str) -> Path:
    d = AUTH_DIR / platform
    d.mkdir(parents=True, exist_ok=True)
    return d


def cookies_file(platform: str) -> Path:
    return _platform_dir(platform) / "cookies.txt"


def browser_data_dir(platform: str) -> Path:
    p = _platform_dir(platform) / "browser_data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def load(platform: str) -> str:
    """Return cookie string ready for MediaCrawler --cookies. Empty if none."""
    # 1. Canonical subdirectory path (written by QR login flow)
    f = cookies_file(platform)
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    # 2. Flat file dropped manually next to other auth files, e.g. bot/auth/xhs-cookies.txt
    flat = AUTH_DIR / f"{platform}-cookies.txt"
    if flat.exists():
        return flat.read_text(encoding="utf-8").strip()
    # 3. Env var fallback
    return os.getenv(f"COOKIES_{platform.upper()}", "").strip()


def save(platform: str, cookies: list[dict]) -> str:
    """Persist a Playwright cookie list, return the joined cookie string."""
    if platform == "xhs":
        # MediaCrawler only reads web_session for xhs (login.py:217)
        wanted = {"web_session"}
        items = [(c["name"], c["value"]) for c in cookies if c["name"] in wanted]
    elif platform == "wb":
        # SUB is the critical cookie; also save SUBP and XSRF-TOKEN when present
        wanted = {"SUB", "SUBP", "XSRF-TOKEN", "SSOLoginState", "ALF"}
        items = [(c["name"], c["value"]) for c in cookies if c["name"] in wanted]
    else:
        items = [(c["name"], c["value"]) for c in cookies]
    text = "; ".join(f"{k}={v}" for k, v in items if v)
    cookies_file(platform).write_text(text, encoding="utf-8")
    return text


def clear(platform: str) -> None:
    f = cookies_file(platform)
    if f.exists():
        f.unlink()
