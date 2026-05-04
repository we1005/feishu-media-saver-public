"""Per-chat pending login session, with TTL.

Single-user-single-platform: any chat may hold at most one pending login at a
time. New URLs that arrive while one is pending get queued by replacing
`pending_url` (only the last URL wins).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from .login_flow import LoginHandle

log = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 5 * 60


@dataclass
class PendingLogin:
    chat_id: str
    handle: LoginHandle
    pending_url: str  # original URL the user sent that triggered the login
    created_at: float


class StateStore:
    def __init__(self, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        self._by_chat: dict[str, PendingLogin] = {}
        self._lock = asyncio.Lock()
        self._ttl = ttl_seconds

    async def set(self, chat_id: str, handle: LoginHandle, pending_url: str) -> None:
        async with self._lock:
            self._by_chat[chat_id] = PendingLogin(
                chat_id=chat_id,
                handle=handle,
                pending_url=pending_url,
                created_at=time.time(),
            )

    async def get(self, chat_id: str) -> PendingLogin | None:
        async with self._lock:
            p = self._by_chat.get(chat_id)
            if not p:
                return None
            if time.time() - p.created_at > self._ttl:
                self._by_chat.pop(chat_id, None)
                # Caller should close the handle if they care about cleanup;
                # we return None so they treat it as expired.
                asyncio.create_task(_safe_close(p))
                return None
            return p

    async def pop(self, chat_id: str) -> PendingLogin | None:
        async with self._lock:
            return self._by_chat.pop(chat_id, None)

    async def replace_url(self, chat_id: str, new_url: str) -> bool:
        async with self._lock:
            p = self._by_chat.get(chat_id)
            if not p:
                return False
            p.pending_url = new_url
            return True


async def _safe_close(p: PendingLogin) -> None:
    from .login_flow import close
    try:
        await close(p.handle)
    except Exception:
        log.exception("error closing expired login %s", p.chat_id)
