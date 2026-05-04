"""Feishu user OAuth for the media-saver app.

Run once to authorize:
    cd /path/to/feishu-media-saver
    uv run --project bot python -m bot.feishu_auth

The bot opens a browser tab for authorization. After the user approves,
tokens are saved to bot/auth/feishu_user_token.json and auto-refreshed on
each subsequent Drive upload.

Requires: http://localhost:8080/callback must be added as a valid redirect URI
in the Feishu developer console → Security Settings → Redirect URLs.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

log = logging.getLogger(__name__)

_TOKEN_FILE = Path(__file__).resolve().parent / "auth" / "feishu_user_token.json"
_REDIRECT_URI = "http://localhost:8080/callback"
_APP_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal"
_TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v1/oidc/access_token"
_REFRESH_URL = "https://open.feishu.cn/open-apis/authen/v1/oidc/refresh_access_token"
_AUTH_BASE = "https://open.feishu.cn/open-apis/authen/v1/authorize"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_token(app_id: str, app_secret: str) -> str | None:
    """Return a valid user_access_token, refreshing if needed. Returns None if not authorized."""
    if not _TOKEN_FILE.exists():
        return None
    try:
        data = json.loads(_TOKEN_FILE.read_text())
    except Exception:
        return None

    # Access token still fresh
    if time.time() < data.get("expires_at", 0) - 60:
        return data["access_token"]

    # Try to refresh
    refresh = data.get("refresh_token")
    if not refresh:
        return None
    try:
        new_data = _do_refresh(app_id, app_secret, refresh)
        _save(new_data)
        return new_data["access_token"]
    except Exception as e:
        log.warning("feishu user token refresh failed: %s", e)
        return None


def authorize(app_id: str, app_secret: str) -> None:
    """Interactive one-time OAuth flow. Opens browser, captures redirect, saves tokens."""
    url = _build_auth_url(app_id)
    print(f"\n请在浏览器中打开以下链接完成授权（正在尝试自动打开）：\n\n  {url}\n")
    webbrowser.open(url)

    code = _capture_code_via_localhost()
    if not code:
        raise RuntimeError("未收到授权码，请重试。")

    data = _exchange_code(app_id, app_secret, code)
    _save(data)
    print(f"\n✅ 授权成功，token 已保存到 {_TOKEN_FILE}")
    print(f"   access_token 有效期：{data.get('expires_in', '?')}s")
    print(f"   refresh_token 有效期：{data.get('refresh_expires_in', '?')}s")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_auth_url(app_id: str) -> str:
    params = {
        "app_id": app_id,
        "redirect_uri": _REDIRECT_URI,
        "response_type": "code",
        "scope": "drive:drive drive:file:upload",
    }
    return f"{_AUTH_BASE}?{urlencode(params)}"


def _capture_code_via_localhost(timeout: int = 120) -> str | None:
    """Spin up a one-shot local HTTP server that captures the OAuth ?code=."""
    code_holder: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            qs = parse_qs(urlparse(self.path).query)
            code = qs.get("code", [None])[0]
            if code:
                code_holder.append(code)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<h2>\xe6\x8e\x88\xe6\x9d\x83\xe6\x88\x90\xe5\x8a\x9f\xef\xbc\x8c\xe5\x8f\xaf\xe4\xbb\xa5\xe5\x85\xb3\xe9\x97\xad\xe6\xad\xa4\xe7\xaa\x97\xe5\x8f\xa3\xe3\x80\x82</h2>")
            else:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"missing code")

        def log_message(self, *_):
            pass  # silence access logs

    server = HTTPServer(("localhost", 8080), Handler)
    server.timeout = 1

    print("等待浏览器授权回调（最多等 120 秒）…")
    deadline = time.time() + timeout
    while time.time() < deadline and not code_holder:
        server.handle_request()
    server.server_close()
    return code_holder[0] if code_holder else None


def _get_app_access_token(app_id: str, app_secret: str) -> str:
    resp = httpx.post(
        _APP_TOKEN_URL,
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=15,
    )
    resp.raise_for_status()
    body = resp.json()
    if body.get("code", 0) != 0:
        raise RuntimeError(f"app_access_token failed: {body}")
    return body["app_access_token"]


def _exchange_code(app_id: str, app_secret: str, code: str) -> dict:
    app_token = _get_app_access_token(app_id, app_secret)
    resp = httpx.post(
        _TOKEN_URL,
        json={"grant_type": "authorization_code", "code": code},
        headers={"Authorization": f"Bearer {app_token}"},
        timeout=15,
    )
    resp.raise_for_status()
    body = resp.json()
    if body.get("code", 0) != 0:
        raise RuntimeError(f"token exchange failed: {body}")
    return body["data"]


def _do_refresh(app_id: str, app_secret: str, refresh_token: str) -> dict:
    app_token = _get_app_access_token(app_id, app_secret)
    resp = httpx.post(
        _REFRESH_URL,
        json={"grant_type": "refresh_token", "refresh_token": refresh_token},
        headers={"Authorization": f"Bearer {app_token}"},
        timeout=15,
    )
    resp.raise_for_status()
    body = resp.json()
    if body.get("code", 0) != 0:
        raise RuntimeError(f"token refresh failed: {body}")
    return body["data"]


def _save(data: dict) -> None:
    _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    data["expires_at"] = time.time() + data.get("expires_in", 7200)
    _TOKEN_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import os
    from dotenv import load_dotenv

    _root = Path(__file__).resolve().parent.parent
    load_dotenv(_root / "bot" / ".env")
    load_dotenv(_root / ".env")

    app_id = os.environ["FEISHU_APP_ID"]
    app_secret = os.environ["FEISHU_APP_SECRET"]

    existing = get_token(app_id, app_secret)
    if existing:
        print(f"✅ 已有有效 token（前 10 位：{existing[:10]}…），无需重新授权。")
        print("如需强制重新授权，请删除 bot/auth/feishu_user_token.json 后重新运行。")
    else:
        authorize(app_id, app_secret)
