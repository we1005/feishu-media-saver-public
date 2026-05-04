"""Subprocess entry point.

Imported and run from MediaCrawler-main/ as cwd. Forces media downloads on
(MediaCrawler doesn't expose ENABLE_GET_MEIDAS via CLI), then delegates to
MediaCrawler's main(). All other args come from sys.argv.
"""
from __future__ import annotations

import sys
from pathlib import Path

# When invoked via `uv run --directory MediaCrawler-main python -m _run_crawler`,
# cwd and sys.path[0] already point at MediaCrawler-main. We just need to flip
# the config flag before main parses argv.
import config as mc_config  # noqa: E402  (MediaCrawler's config package)

mc_config.ENABLE_GET_MEIDAS = True
mc_config.ENABLE_CDP_MODE = False  # headless Playwright only; no user browser needed

from tools.app_runner import run  # noqa: E402
import main as crawler_main  # noqa: E402

# ── Douyin login patches ────────────────────────────────────────────────────
try:
    from media_platform.douyin.login import DouYinLogin  # noqa: E402
    from tools import utils as mc_utils  # noqa: E402  (MediaCrawler's tools.utils)

    # popup_login_dialog: The original waits 30s for a login dialog that never
    # appears in cookie-login mode. Skip it — login_by_cookies() handles auth.
    async def _safe_popup_login_dialog(self):  # type: ignore[override]
        pass

    DouYinLogin.popup_login_dialog = _safe_popup_login_dialog

    # login_by_cookies: After setting cookies we must reload the page so that
    # Douyin's JS runs in an authenticated context and populates localStorage
    # (including xmst = msToken used for a_bogus API request signing).
    # Without the reload the API returns an empty body ("account blocked").
    _orig_login_by_cookies = DouYinLogin.login_by_cookies

    async def _patched_login_by_cookies(self):  # type: ignore[override]
        await _orig_login_by_cookies(self)
        await self.context_page.reload()
        try:
            await self.context_page.wait_for_load_state("networkidle", timeout=20_000)
        except Exception:
            pass  # Timeout is fine — proceed with whatever loaded.

    DouYinLogin.login_by_cookies = _patched_login_by_cookies

    # check_login_state: decorated with @retry(stop=stop_after_attempt(600)),
    # it polls every 1s for LOGIN_STATUS cookie — which is only set by Douyin's
    # JS after a page reload, not present in a browser-extension cookie dump.
    # Replacing the method bypasses the retry decorator entirely and returns
    # True immediately when sessionid + uid_tt (our real auth tokens) are found.
    async def _fast_check_login_state(self) -> bool:  # type: ignore[override]
        current_cookie = await self.browser_context.cookies()
        _, cookie_dict = mc_utils.convert_cookies(current_cookie)
        if cookie_dict.get("sessionid") and cookie_dict.get("uid_tt"):
            return True
        for page in self.browser_context.pages:
            try:
                ls = await page.evaluate("() => window.localStorage")
                if ls.get("HasUserLogin", "") == "1":
                    return True
            except Exception:
                pass
        return cookie_dict.get("LOGIN_STATUS") == "1"

    DouYinLogin.check_login_state = _fast_check_login_state
except Exception:
    pass  # If the import fails (wrong platform), skip the patches.


def _force_stop() -> None:
    c = crawler_main.crawler
    if not c:
        return
    cdp_manager = getattr(c, "cdp_manager", None)
    launcher = getattr(cdp_manager, "launcher", None)
    if launcher:
        try:
            launcher.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    run(
        crawler_main.main,
        crawler_main.async_cleanup,
        cleanup_timeout_seconds=15.0,
        on_first_interrupt=_force_stop,
    )
