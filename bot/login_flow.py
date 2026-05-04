"""Per-platform interactive QR login driven by Feishu chat.

Lifecycle:
    handle = await start(platform)        # opens browser, captures QR PNG
    # bot uploads handle.qr_path image to Feishu, waits for "ok"
    ok, msg = await verify_and_save(handle)
    # always: await close(handle)

The login session keeps a Playwright browser alive between start() and
close() so the QR scan happens in the same context the verify check uses.

Selectors mirror MediaCrawler's media_platform/<p>/login.py — extracting the
QR's base64 src and validating completion via cookie / API the same way.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

from . import cookie_store

log = logging.getLogger(__name__)

PLATFORM_LOGIN_URL = {
    "xhs":  "https://www.xiaohongshu.com",
    "dy":   "https://www.douyin.com",
    "bili": "https://www.bilibili.com",
    "wb":   "https://weibo.com",
}


@dataclass
class LoginHandle:
    platform: str
    qr_path: Path
    pw: Playwright
    context: BrowserContext
    page: Page
    started_at: float = field(default_factory=time.time)
    initial_xhs_session: str = ""  # for xhs cookie-change check


async def start(platform: str, qr_dir: Path) -> LoginHandle:
    if platform not in PLATFORM_LOGIN_URL:
        raise ValueError(f"unsupported platform: {platform}")
    qr_dir.mkdir(parents=True, exist_ok=True)
    qr_path = qr_dir / f"{platform}_{int(time.time())}.png"

    pw = await async_playwright().start()
    context = await pw.chromium.launch_persistent_context(
        user_data_dir=str(cookie_store.browser_data_dir(platform)),
        headless=True,
        viewport={"width": 1280, "height": 800},
        user_agent=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
    )
    page = context.pages[0] if context.pages else await context.new_page()
    log.info("[%s] navigating to %s", platform, PLATFORM_LOGIN_URL[platform])
    await page.goto(PLATFORM_LOGIN_URL[platform], wait_until="domcontentloaded")
    await asyncio.sleep(2)

    base64_qr = await _capture_qr(platform, page)
    _decode_to_png(base64_qr, qr_path)
    log.info("[%s] QR saved to %s", platform, qr_path)

    initial_xhs_session = ""
    if platform == "xhs":
        for c in await context.cookies():
            if c["name"] == "web_session":
                initial_xhs_session = c["value"]
                break

    return LoginHandle(
        platform=platform,
        qr_path=qr_path,
        pw=pw,
        context=context,
        page=page,
        initial_xhs_session=initial_xhs_session,
    )


async def verify_and_save(handle: LoginHandle) -> tuple[bool, str]:
    """Check whether the user has completed the QR scan. Saves cookies on success."""
    plat = handle.platform
    try:
        ok = await _check_logged_in(handle)
    except Exception as e:
        log.exception("[%s] verify error", plat)
        return False, f"验证时出错：{e}"

    if not ok:
        return False, "未检测到登录态，请确认已扫码并在手机端确认，然后再回复 ok。"

    # Give the page a moment to set all cookies after redirect.
    await asyncio.sleep(3)
    cookies = await handle.context.cookies()
    saved = cookie_store.save(plat, cookies)
    if not saved:
        return False, "登录后未拿到 cookie，可能扫码未完成。"
    return True, "登录成功，已保存凭据。"


async def close(handle: LoginHandle) -> None:
    try:
        await handle.context.close()
    except Exception:
        pass
    try:
        await handle.pw.stop()
    except Exception:
        pass
    try:
        if handle.qr_path.exists():
            handle.qr_path.unlink()
    except Exception:
        pass


# --- internals ----------------------------------------------------------------


async def _capture_qr(platform: str, page: Page) -> str:
    """Return the QR's base64-encoded image data (without 'data:image/png;base64,' prefix)."""
    if platform == "xhs":
        selector = "xpath=//img[@class='qrcode-img']"
        return await _find_qr_with_fallback(
            page, selector,
            fallback_click_selector="xpath=//*[@id='app']/div[1]/div[2]/div[1]/ul/div[1]/button",
        )
    if platform == "bili":
        await page.locator(
            "xpath=//div[@class='right-entry__outside go-login-btn']//div"
        ).first.click(timeout=10000)
        await asyncio.sleep(1)
        selector = "xpath=//div[@class='login-scan-box']//img"
        return await _find_qr(page, selector)
    if platform == "dy":
        try:
            await page.wait_for_selector("xpath=//div[@id='login-panel-new']", timeout=10000)
        except Exception:
            try:
                await page.locator("xpath=//p[text() = '登录']").first.click(timeout=5000)
                await asyncio.sleep(1)
            except Exception:
                pass
        selector = "xpath=//div[@id='animate_qrcode_container']//img"
        return await _find_qr(page, selector)
    if platform == "wb":
        return await _capture_weibo_qr(page)
    raise ValueError(platform)


async def _find_qr(page: Page, selector: str, timeout_ms: int = 15000) -> str:
    el = page.locator(selector).first
    await el.wait_for(state="visible", timeout=timeout_ms)
    src = await el.get_attribute("src")
    if not src:
        raise RuntimeError(f"QR element has no src: {selector}")
    return _strip_data_url(src)


async def _find_qr_with_fallback(
    page: Page, selector: str, fallback_click_selector: str, timeout_ms: int = 8000,
) -> str:
    try:
        return await _find_qr(page, selector, timeout_ms=timeout_ms)
    except Exception:
        log.info("QR not auto-popped, clicking %s", fallback_click_selector)
        try:
            await page.locator(fallback_click_selector).first.click(timeout=5000)
        except Exception:
            pass
        await asyncio.sleep(1)
        return await _find_qr(page, selector, timeout_ms=timeout_ms)


def _strip_data_url(src: str) -> str:
    if "," in src and src.startswith("data:"):
        return src.split(",", 1)[1]
    return src


def _decode_to_png(b64: str, path: Path) -> None:
    raw = base64.b64decode(b64)
    path.write_bytes(raw)


async def _capture_weibo_qr(page: Page) -> str:
    """Weibo web QR login: click 扫码 tab then grab the QR image."""
    # The weibo.com homepage shows a login box on the right; click the QR/scan tab.
    try:
        await page.wait_for_selector("xpath=//div[contains(@class,'login')]", timeout=8000)
    except Exception:
        pass
    # Try clicking the QR / 扫码登录 tab (varies by page version)
    for selector in [
        "xpath=//a[contains(text(),'扫码登录')]",
        "xpath=//span[contains(text(),'扫码登录')]",
        "xpath=//li[@title='扫码登录']",
        "xpath=//div[@class='qrcode']//a",
    ]:
        try:
            await page.locator(selector).first.click(timeout=3000)
            await asyncio.sleep(1)
            break
        except Exception:
            pass
    # The QR code img element in weibo's login panel
    for qr_selector in [
        "xpath=//img[contains(@src,'qrcode') or contains(@class,'qrcode')]",
        "xpath=//div[contains(@class,'qrcode')]//img",
        "xpath=//div[@class='login_qrcode_content']//img",
    ]:
        try:
            src = await _find_qr(page, qr_selector, timeout_ms=8000)
            return src
        except Exception:
            pass
    # Last resort: screenshot the whole login area as PNG
    el = page.locator("xpath=//div[contains(@class,'login')]").first
    await el.wait_for(state="visible", timeout=8000)
    png = await el.screenshot()
    import base64 as _b64
    return _b64.b64encode(png).decode()


async def _check_logged_in(handle: LoginHandle) -> bool:
    plat = handle.platform
    cookies: list[dict[str, Any]] = await handle.context.cookies()
    cookie_dict = {c["name"]: c["value"] for c in cookies}

    if plat == "xhs":
        web_session = cookie_dict.get("web_session", "")
        if web_session and web_session != handle.initial_xhs_session:
            return True
        # Belt-and-braces: query selfinfo
        return await _xhs_selfinfo_ok(handle.page)

    if plat == "bili":
        if cookie_dict.get("SESSDATA") or cookie_dict.get("DedeUserID"):
            return True
        return await _bili_nav_ok(handle.page)

    if plat == "dy":
        if cookie_dict.get("LOGIN_STATUS") == "1":
            return True
        try:
            ls = await handle.page.evaluate("() => window.localStorage.getItem('HasUserLogin')")
            return ls == "1"
        except Exception:
            return False

    if plat == "wb":
        # SUB cookie presence indicates logged-in
        if cookie_dict.get("SUB"):
            return True
        # Belt-and-braces: call m.weibo.cn/api/config
        return await _weibo_login_ok(handle.page)

    return False


async def _xhs_selfinfo_ok(page: Page) -> bool:
    try:
        result = await page.evaluate(
            """async () => {
                const r = await fetch('/api/sns/web/v1/user/selfinfo', {credentials: 'include'});
                if (!r.ok) return false;
                const j = await r.json();
                return j && j.success === true;
            }"""
        )
        return bool(result)
    except Exception:
        return False


async def _weibo_login_ok(page: Page) -> bool:
    try:
        result = await page.evaluate(
            """async () => {
                const r = await fetch('https://m.weibo.cn/api/config', {credentials: 'include'});
                if (!r.ok) return false;
                const j = await r.json();
                return !!(j && j.data && j.data.login);
            }"""
        )
        return bool(result)
    except Exception:
        return False


async def _bili_nav_ok(page: Page) -> bool:
    try:
        result = await page.evaluate(
            """async () => {
                const r = await fetch('https://api.bilibili.com/x/web-interface/nav', {credentials: 'include'});
                if (!r.ok) return false;
                const j = await r.json();
                return !!(j && j.data && j.data.isLogin);
            }"""
        )
        return bool(result)
    except Exception:
        return False
