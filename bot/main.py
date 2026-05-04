"""Bot entry point: long-connection client → state-machine handler.

Per-chat state:
    IDLE                                    — listening for URLs
    AWAITING_SCAN(platform, pending_url)    — QR sent, waiting for "ok" / "cancel"
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from . import login_flow, url_parser
from .config import Settings, configure_logging, load
from .crawler import CrawlError, LoginRequiredError, cleanup, crawl
from .feishu_uploader import FeishuUploader
from .state import StateStore

log = logging.getLogger("bot")


def _extract_text(message_obj) -> str:
    msg_type = message_obj.message_type
    raw = message_obj.content or "{}"
    try:
        content = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if msg_type == "text":
        return content.get("text", "")
    if msg_type == "post":
        parts: list[str] = []
        for line in content.get("content", []) or []:
            for node in line:
                if node.get("text"):
                    parts.append(node["text"])
                if node.get("href"):
                    parts.append(node["href"])
        return " ".join(parts)
    return ""


def _is_ok(text: str) -> bool:
    return text.strip().lower() in {"ok", "好", "好了", "扫完了", "done"}


def _is_cancel(text: str) -> bool:
    return text.strip().lower() in {"cancel", "取消", "/cancel"}


class Bot:
    def __init__(self, settings: Settings, client: lark.Client, loop: asyncio.AbstractEventLoop):
        self.settings = settings
        self.client = client
        self.loop = loop
        self.uploader = FeishuUploader(client, settings.drive_folder_token)
        self.state = StateStore()
        self.qr_dir = settings.download_root / "qr"

    # --- entry from SDK thread ---------------------------------------------

    def on_message(self, data: P2ImMessageReceiveV1) -> None:
        msg = data.event.message
        chat_id = msg.chat_id or msg.message_id  # chat_id is always present for p2p
        text = _extract_text(msg)
        log.info("recv chat_id=%s message_id=%s text=%r", chat_id, msg.message_id, text[:200])
        asyncio.run_coroutine_threadsafe(
            self._dispatch(chat_id, msg.message_id, text), self.loop,
        )

    # --- routing -----------------------------------------------------------

    async def _dispatch(self, chat_id: str, message_id: str, text: str) -> None:
        try:
            pending = await self.state.get(chat_id)
            if pending:
                await self._handle_pending(chat_id, message_id, text, pending)
                return
            await self._handle_idle(chat_id, message_id, text)
        except Exception:
            log.exception("dispatch crashed")
            try:
                await self.uploader.reply_text(message_id, "❌ 内部错误，请查看 bot 日志。")
            except Exception:
                pass

    async def _handle_idle(self, chat_id: str, message_id: str, text: str) -> None:
        url = url_parser.extract_first_url(text)
        if not url:
            await self.uploader.reply_text(
                message_id, "请发送一条小红书 / 抖音 / Bilibili 的链接。"
            )
            return
        try:
            parsed = url_parser.parse(url)
        except url_parser.UnsupportedURL as e:
            await self.uploader.reply_text(message_id, str(e))
            return
        await self._try_crawl(chat_id, message_id, parsed.platform, parsed.url)

    async def _handle_pending(self, chat_id: str, message_id: str, text: str, pending) -> None:
        if _is_cancel(text):
            await self.state.pop(chat_id)
            await login_flow.close(pending.handle)
            await self.uploader.reply_text(message_id, "已取消扫码登录。")
            return
        if _is_ok(text):
            await self.uploader.reply_text(message_id, "🔍 正在验证登录态…")
            ok, msg = await login_flow.verify_and_save(pending.handle)
            if not ok:
                await self.uploader.reply_text(message_id, f"❌ {msg}")
                return
            await self.state.pop(chat_id)
            await login_flow.close(pending.handle)
            await self.uploader.reply_text(
                message_id, f"✅ {msg}\n继续下载之前的链接…"
            )
            await self._try_crawl(chat_id, message_id, pending.handle.platform, pending.pending_url)
            return
        # New URL while pending — replace queued URL and remind user
        url = url_parser.extract_first_url(text)
        if url:
            await self.state.replace_url(chat_id, url)
            await self.uploader.reply_text(
                message_id,
                f"已记下新链接，等你扫完码回 ok 后下载。如要取消请回复 cancel。",
            )
            return
        await self.uploader.reply_text(
            message_id,
            "你正在扫码登录中。扫完后回复 ok 继续，或回复 cancel 取消。",
        )

    # --- crawl + login flow -------------------------------------------------

    async def _try_crawl(self, chat_id: str, message_id: str, platform: str, url: str) -> None:
        await self.uploader.reply_text(message_id, f"⏳ 正在下载 ({platform}) ...")
        job_dir = None
        try:
            job_dir, files = await crawl(platform, url, self.settings)
            for f in files:
                try:
                    result = await self.uploader.dispatch(message_id, f)
                    log.info("uploaded: %s", result.summary)
                except Exception:
                    log.exception("upload failed: %s", f)
                    await self.uploader.reply_text(message_id, f"⚠️ 上传失败：{f.name}")
            await self.uploader.reply_text(message_id, f"✅ 完成，共 {len(files)} 个文件。")
        except LoginRequiredError as e:
            await self._begin_login(chat_id, message_id, e.platform, url, str(e))
        except CrawlError as e:
            await self.uploader.reply_text(message_id, f"❌ {e}")
        finally:
            if job_dir:
                cleanup(job_dir)

    async def _begin_login(
        self, chat_id: str, message_id: str, platform: str, pending_url: str, reason: str,
    ) -> None:
        await self.uploader.reply_text(message_id, f"🔐 {reason}\n正在生成二维码…")
        try:
            handle = await login_flow.start(platform, self.qr_dir)
        except Exception as e:
            log.exception("login start failed")
            await self.uploader.reply_text(
                message_id, f"❌ 启动扫码登录失败：{e}",
            )
            return
        try:
            await self.uploader.reply_image(message_id, handle.qr_path)
        except Exception:
            log.exception("send QR image failed")
            await login_flow.close(handle)
            await self.uploader.reply_text(message_id, "❌ 发送二维码失败。")
            return
        await self.state.set(chat_id, handle, pending_url)
        await self.uploader.reply_text(
            message_id,
            "📱 用对应平台 App 扫码登录后回复 ok 继续；回复 cancel 可取消。\n"
            "5 分钟内未回复将自动作废。",
        )


def main() -> None:
    settings = load()
    configure_logging(settings.log_level)

    client = (
        lark.Client.builder()
        .app_id(settings.app_id)
        .app_secret(settings.app_secret)
        .log_level(getattr(lark.LogLevel, settings.log_level.upper(), lark.LogLevel.INFO))
        .build()
    )

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True, name="bot-aio").start()

    bot = Bot(settings, client, loop)
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(bot.on_message)
        .build()
    )

    log.info("starting Feishu long-connection client...")
    ws = lark.ws.Client(
        settings.app_id,
        settings.app_secret,
        event_handler=handler,
        log_level=getattr(lark.LogLevel, settings.log_level.upper(), lark.LogLevel.INFO),
    )
    ws.start()  # blocks


if __name__ == "__main__":
    main()
