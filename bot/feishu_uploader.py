"""Wrap lark-oapi for image/file uploads, drive uploads, and message replies.

All Feishu SDK calls are sync; we offload them to a thread pool so the bot's
event loop stays responsive. Routing:
  - FEISHU_DRIVE_FOLDER_TOKEN set → always upload to Drive, reply with link
  - FEISHU_DRIVE_FOLDER_TOKEN not set → route by size:
      image (jpg/png/webp/gif) ≤ 10MB → im.v1.image → reply msg_type=image
      mp4 ≤ 30MB                       → im.v1.file (file_type=mp4) → reply msg_type=media
      other ≤ 30MB                     → im.v1.file (file_type=stream) → reply msg_type=file
      anything > 30MB                  → warn (no Drive configured)
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path

import lark_oapi as lark
from lark_oapi.api.drive.v1 import (
    FileUploadInfo,
    UploadAllFileRequest,
    UploadAllFileRequestBody,
    UploadFinishFileRequest,
    UploadFinishFileRequestBody,
    UploadPartFileRequest,
    UploadPartFileRequestBody,
    UploadPrepareFileRequest,
)
from lark_oapi.api.im.v1 import (
    CreateFileRequest,
    CreateFileRequestBody,
    CreateImageRequest,
    CreateImageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}

CHAT_IMAGE_LIMIT = 10 * 1024 * 1024
CHAT_FILE_LIMIT = 30 * 1024 * 1024
DRIVE_UPLOAD_ALL_LIMIT = 20 * 1024 * 1024
DRIVE_PART_SIZE = 4 * 1024 * 1024


@dataclass
class UploadResult:
    summary: str  # human-readable line for logging / reply text


class FeishuUploader:
    def __init__(self, client: lark.Client, drive_folder_token: str) -> None:
        self.client = client
        self.drive_folder_token = drive_folder_token

    async def dispatch(self, message_id: str, path: Path) -> UploadResult:
        size = path.stat().st_size
        ext = path.suffix.lower()
        # Live photo clip mp4 (filename pattern: <id>_clip<NN>.mp4) — distinguish in summary.
        is_live_clip = ext == ".mp4" and "_clip" in path.stem
        kind_label = "live-clip" if is_live_clip else ("video" if ext in VIDEO_EXTS else "image" if ext in IMAGE_EXTS else "file")

        # When Drive is configured, always archive there regardless of size.
        if not self.drive_folder_token:
            if ext in IMAGE_EXTS and size <= CHAT_IMAGE_LIMIT:
                key = await asyncio.to_thread(self._upload_image, path)
                await asyncio.to_thread(self._reply, message_id, "image", {"image_key": key})
                return UploadResult(f"image {path.name} ({_human(size)})")

            if size <= CHAT_FILE_LIMIT:
                # Live clip and any mp4/mov go through im.v1.file with file_type=mp4 so
                # Feishu renders them as inline media (msg_type=media).
                file_type = "mp4" if ext == ".mp4" else "stream"
                key = await asyncio.to_thread(self._upload_chat_file, path, file_type)
                if ext in VIDEO_EXTS:
                    await asyncio.to_thread(self._reply, message_id, "media", {"file_key": key})
                    return UploadResult(f"{kind_label} {path.name} ({_human(size)})")
                await asyncio.to_thread(self._reply, message_id, "file", {"file_key": key})
                return UploadResult(f"file {path.name} ({_human(size)})")

        # Drive configured (or file too big for chat) → Drive.
        if not self.drive_folder_token:
            await asyncio.to_thread(
                self._reply, message_id, "text",
                {"text": f"⚠️ {path.name} 大小 {_human(size)} 超过飞书消息 30MB 上限，且未配置 FEISHU_DRIVE_FOLDER_TOKEN。"},
            )
            return UploadResult(f"skipped {path.name}: too large, no drive folder")

        url = await asyncio.to_thread(self._upload_to_drive, path)
        prefix = "🎬 实况" if is_live_clip else "📦"
        await asyncio.to_thread(
            self._reply, message_id, "text",
            {"text": f"{prefix} {path.name} ({_human(size)}) 已转存到云空间：\n{url}"},
        )
        return UploadResult(f"drive[{kind_label}] {path.name} ({_human(size)}) → {url}")

    async def reply_text(self, message_id: str, text: str) -> None:
        await asyncio.to_thread(self._reply, message_id, "text", {"text": text})

    async def reply_image(self, message_id: str, path: Path) -> None:
        key = await asyncio.to_thread(self._upload_image, path)
        await asyncio.to_thread(self._reply, message_id, "image", {"image_key": key})

    # --- sync helpers (run in a worker thread) -----------------------------

    def _upload_image(self, path: Path) -> str:
        with open(path, "rb") as f:
            req = (
                CreateImageRequest.builder()
                .request_body(
                    CreateImageRequestBody.builder()
                    .image_type("message")
                    .image(f)
                    .build()
                )
                .build()
            )
            resp = self.client.im.v1.image.create(req)
        if not resp.success():
            raise RuntimeError(f"upload image failed: {resp.code} {resp.msg}")
        return resp.data.image_key

    def _upload_chat_file(self, path: Path, file_type: str) -> str:
        with open(path, "rb") as f:
            req = (
                CreateFileRequest.builder()
                .request_body(
                    CreateFileRequestBody.builder()
                    .file_type(file_type)
                    .file_name(path.name)
                    .file(f)
                    .build()
                )
                .build()
            )
            resp = self.client.im.v1.file.create(req)
        if not resp.success():
            raise RuntimeError(f"upload file failed: {resp.code} {resp.msg}")
        return resp.data.file_key

    def _reply(self, message_id: str, msg_type: str, content: dict) -> None:
        req = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .content(json.dumps(content, ensure_ascii=False))
                .msg_type(msg_type)
                .build()
            )
            .build()
        )
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            raise RuntimeError(f"reply failed: {resp.code} {resp.msg}")

    def _upload_to_drive(self, path: Path) -> str:
        size = path.stat().st_size
        if size <= DRIVE_UPLOAD_ALL_LIMIT:
            file_token = self._drive_upload_all(path, size)
        else:
            file_token = self._drive_upload_chunked(path, size)
        return f"https://feishu.cn/file/{file_token}"

    def _drive_upload_all(self, path: Path, size: int) -> str:
        with open(path, "rb") as f:
            req = (
                UploadAllFileRequest.builder()
                .request_body(
                    UploadAllFileRequestBody.builder()
                    .file_name(path.name)
                    .parent_type("explorer")
                    .parent_node(self.drive_folder_token)
                    .size(size)
                    .file(f)
                    .build()
                )
                .build()
            )
            resp = self.client.drive.v1.file.upload_all(req)
        if not resp.success():
            raise RuntimeError(f"drive upload_all failed: {resp.code} {resp.msg}")
        return resp.data.file_token

    def _drive_upload_chunked(self, path: Path, size: int) -> str:
        # 1. prepare
        prep_req = (
            UploadPrepareFileRequest.builder()
            .request_body(
                FileUploadInfo.builder()
                .file_name(path.name)
                .parent_type("explorer")
                .parent_node(self.drive_folder_token)
                .size(size)
                .build()
            )
            .build()
        )
        prep_resp = self.client.drive.v1.file.upload_prepare(prep_req)
        if not prep_resp.success():
            raise RuntimeError(f"upload_prepare failed: {prep_resp.code} {prep_resp.msg}")
        upload_id = prep_resp.data.upload_id
        block_size = prep_resp.data.block_size or DRIVE_PART_SIZE
        block_count = prep_resp.data.block_num or math.ceil(size / block_size)

        # 2. parts
        with open(path, "rb") as f:
            for seq in range(block_count):
                chunk = f.read(block_size)
                part_req = (
                    UploadPartFileRequest.builder()
                    .request_body(
                        UploadPartFileRequestBody.builder()
                        .upload_id(upload_id)
                        .seq(seq)
                        .size(len(chunk))
                        .file(chunk)
                        .build()
                    )
                    .build()
                )
                part_resp = self.client.drive.v1.file.upload_part(part_req)
                if not part_resp.success():
                    raise RuntimeError(f"upload_part seq={seq} failed: {part_resp.code} {part_resp.msg}")

        # 3. finish
        fin_req = (
            UploadFinishFileRequest.builder()
            .request_body(
                UploadFinishFileRequestBody.builder()
                .upload_id(upload_id)
                .block_num(block_count)
                .build()
            )
            .build()
        )
        fin_resp = self.client.drive.v1.file.upload_finish(fin_req)
        if not fin_resp.success():
            raise RuntimeError(f"upload_finish failed: {fin_resp.code} {fin_resp.msg}")
        return fin_resp.data.file_token


def _human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f}{unit}" if unit != "B" else f"{size}{unit}"
        size /= 1024
    return f"{size:.1f}GB"
