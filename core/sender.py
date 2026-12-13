"""Convert parser results into MaiBot message segments across all supported adapters."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from .config import PluginConfig
from .data import (
    AudioContent,
    DynamicContent,
    FileContent,
    GraphicsContent,
    ImageContent,
    ParseResult,
    SendGroup,
    TextContent,
    VideoContent,
)
from .exception import (
    DownloadLimitException,
    DurationLimitException,
    SizeLimitException,
    TransferLimitException,
    UnsupportedMediaException,
    ZeroSizeException,
)
from .log import logger
from .render import Renderer
from .utils import (
    compress_video_to_fit,
    ensure_mp4_container,
    is_qq_official_voice_format,
    transcode_video_audio_to_lc,
)

# Host RPC 帧上限为 32 MiB；20 MiB 原文件经 Base64 编码后约 26.7 MiB，预留充足封装空间。
INLINE_BYTES = 20 * 1024 * 1024
# NapCat 流式上传分片大小：2 MiB 原字节 -> ~2.67 MiB Base64，远低于 32 MiB IPC 帧上限。
STREAM_CHUNK_BYTES = 2 * 1024 * 1024
_UPLOAD_STREAM_API = "adapter.napcat.file.upload_file_stream"
_URL_SCRUB_RE = re.compile(r"https?://\S+")

_MEDIA_KIND_LABELS = {
    "video": "视频",
    "file": "文件",
    "voice": "语音",
    "image": "图片",
}


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    media_kinds: frozenset[str]
    forward: bool = False
    stream_upload: bool = False
    shared_paths: bool = False
    inline_bytes: int = INLINE_BYTES


ADAPTER_CAPABILITIES: dict[str, AdapterCapabilities] = {
    "napcat": AdapterCapabilities(
        media_kinds=frozenset({"image", "voice", "video", "file"}),
        forward=True,
        stream_upload=True,
        shared_paths=True,
        inline_bytes=INLINE_BYTES,
    ),
    "qq_official": AdapterCapabilities(
        media_kinds=frozenset({"image", "voice", "video", "file"}),
        forward=False,
        stream_upload=False,
        shared_paths=False,
        inline_bytes=INLINE_BYTES,
    ),
    "telegram": AdapterCapabilities(
        media_kinds=frozenset({"image", "voice"}),
        forward=True,
        stream_upload=False,
        shared_paths=False,
        inline_bytes=12 * 1024 * 1024,
    ),
    "weixin_clawbot": AdapterCapabilities(
        media_kinds=frozenset({"image"}),
        forward=False,
        stream_upload=False,
        shared_paths=False,
        inline_bytes=11 * 1024 * 1024,
    ),
    "basic": AdapterCapabilities(
        media_kinds=frozenset({"image"}),
        forward=False,
        stream_upload=False,
        shared_paths=False,
        inline_bytes=16 * 1024 * 1024,
    ),
}


def text(value: str) -> dict:
    return {"type": "text", "data": value}


def _safe_error_summary(exc: Exception) -> str:
    raw = str(exc or "").strip()
    if not raw:
        return type(exc).__name__
    cleaned = _URL_SCRUB_RE.sub("<url>", raw)
    return cleaned[:160]


def _safe_filename(name: str, fallback: str = "media.bin") -> str:
    base = Path(str(name or "").replace("\\", "/")).name.strip()
    base = "".join(ch for ch in base if ord(ch) >= 32 and ch not in '<>:"|?*')
    if not base or base in {".", ".."}:
        return fallback
    return base


def _check_onebot_ok(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise RuntimeError("适配器返回非字典响应")
    status = str(result.get("status") or "").strip().lower()
    retcode = result.get("retcode")
    if (status and status != "ok") or (
        retcode is not None and str(retcode).strip() not in {"", "0"}
    ):
        msg = str(result.get("message") or result.get("wording") or "").strip()
        raise RuntimeError(msg or f"OneBot 调用失败(retcode={retcode})")
    return result


def _format_remote_file_uri(remote_path: str) -> str:
    value = str(remote_path or "").strip()
    if not value:
        return ""
    if value.startswith(("file://", "http://", "https://", "base64://")):
        return value
    if value.startswith("/"):
        return f"file://{value}"
    return value


def _cancel_task_if_pending(item: Any) -> None:
    task = getattr(item, "path_task", None)
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()


class MessageSender:
    def __init__(self, config: PluginConfig, renderer: Renderer, send, api_call=None):
        self.cfg = config
        self.renderer = renderer
        self.send = send
        self.api_call = api_call

    @property
    def send_timeout_ms(self) -> int:
        """Keep media RPCs alive longer than the host's 30-second default."""

        return max(1000, int(float(self.cfg.send_timeout) * 1000))

    def resolve_adapter_mode(self, adapter_mode: str | None = None) -> str:
        configured = str(getattr(self.cfg, "adapter_mode", "auto") or "auto").strip()
        if configured != "auto":
            return configured if configured in ADAPTER_CAPABILITIES else "basic"
        if adapter_mode and adapter_mode in ADAPTER_CAPABILITIES:
            return adapter_mode
        return "napcat"

    def _capabilities(self, mode: str) -> AdapterCapabilities:
        return ADAPTER_CAPABILITIES.get(mode, ADAPTER_CAPABILITIES["basic"])

    def _inline_limit(self, mode: str) -> int:
        return min(INLINE_BYTES, self._capabilities(mode).inline_bytes)

    def _item_media_kind(self, item: Any, mode: str) -> str | None:
        if isinstance(item, (ImageContent, GraphicsContent)):
            return "image"
        if isinstance(item, (VideoContent, DynamicContent)):
            return "video"
        if isinstance(item, AudioContent):
            if self.cfg.audio_to_file:
                if "file" in self._capabilities(mode).media_kinds:
                    return "file"
                # Telegram 等适配器不支持文件但支持语音，音频可自动改走语音。
                if "voice" in self._capabilities(mode).media_kinds:
                    return "voice"
                return "file"
            return "voice"
        if isinstance(item, FileContent):
            return "file"
        return None

    async def _upload_napcat_stream(
        self, path: Path, display_name: str
    ) -> str | None:
        if self.api_call is None:
            return None

        size = path.stat().st_size
        if size <= 0:
            return None

        def _compute_sha256() -> str:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                while block := handle.read(1024 * 1024):
                    digest.update(block)
            return digest.hexdigest()

        stream_id = f"mp_{uuid4().hex}"
        safe_name = _safe_filename(display_name, path.name)
        remote_name = f"{stream_id[:11]}_{safe_name}"
        total_chunks = (size + STREAM_CHUNK_BYTES - 1) // STREAM_CHUNK_BYTES
        retention_ms = max(300_000, self.send_timeout_ms + 60_000)
        started = False

        try:
            expected_sha256 = await asyncio.to_thread(_compute_sha256)
            for chunk_index in range(total_chunks):
                offset = chunk_index * STREAM_CHUNK_BYTES

                def _read_chunk_b64(pos: int = offset) -> str:
                    with path.open("rb") as handle:
                        handle.seek(pos)
                        raw = handle.read(STREAM_CHUNK_BYTES)
                    return base64.b64encode(raw).decode("ascii")

                chunk_b64 = await asyncio.to_thread(_read_chunk_b64)
                params: dict[str, Any] = {
                    "stream_id": stream_id,
                    "chunk_data": chunk_b64,
                    "chunk_index": chunk_index,
                    "total_chunks": total_chunks,
                }
                if chunk_index == 0:
                    params.update(
                        {
                            "file_size": size,
                            "filename": remote_name,
                            "expected_sha256": expected_sha256,
                            "file_retention": retention_ms,
                        }
                    )
                res = await self.api_call(
                    _UPLOAD_STREAM_API,
                    version="1",
                    params=params,
                )
                _check_onebot_ok(res)
                started = True

            final_res = _check_onebot_ok(
                await self.api_call(
                    _UPLOAD_STREAM_API,
                    version="1",
                    params={"stream_id": stream_id, "is_complete": True},
                )
            )
            data = final_res.get("data")
            remote_path = (
                data.get("file_path")
                if isinstance(data, dict)
                else final_res.get("file_path")
            )
            uri = _format_remote_file_uri(str(remote_path or ""))
            if not uri:
                raise RuntimeError("流式上传完成但未返回 file_path")
            logger.info(
                "NapCat 分片流式上传成功：%s（%.2f MB，%d 片）",
                safe_name,
                size / 1024 / 1024,
                total_chunks,
            )
            return uri
        except asyncio.CancelledError:
            if started:
                try:
                    await self.api_call(
                        _UPLOAD_STREAM_API,
                        version="1",
                        params={"stream_id": stream_id, "reset": True},
                    )
                except Exception:
                    pass
            raise
        except Exception as exc:
            logger.warning(
                "NapCat 分片流式上传不可用或失败（%s）：%s",
                type(exc).__name__,
                _safe_error_summary(exc),
            )
            if started:
                try:
                    await self.api_call(
                        _UPLOAD_STREAM_API,
                        version="1",
                        params={"stream_id": stream_id, "reset": True},
                    )
                except Exception:
                    pass
            return None

    async def _build_inline_segment(
        self, kind: str, path: Path, mode: str, display_name: str
    ) -> tuple[dict, int]:
        size = path.stat().st_size
        encoded = await asyncio.to_thread(
            lambda: base64.b64encode(path.read_bytes()).decode("ascii")
        )
        if kind in ("image", "voice"):
            return {"type": kind, "binary_data_base64": encoded}, size
        if mode == "qq_official":
            payload = {"name": display_name, "base64": encoded}
            if kind == "file":
                return {"type": "file", "data": payload}, size
            return {"type": "dict", "data": {"type": kind, "data": payload}}, size
        if kind == "video":
            payload = {"name": display_name, "binary_data_base64": encoded}
            return {"type": "dict", "data": {"type": kind, "data": payload}}, size
        return {
            "type": "file",
            "data": {"name": display_name, "url": "base64://" + encoded},
        }, size

    @staticmethod
    def _build_remote_segment(
        kind: str, uri: str, display_name: str
    ) -> tuple[dict, int]:
        if kind == "file":
            return {"type": "file", "data": {"name": display_name, "url": uri}}, 0
        if kind == "video":
            return {
                "type": "dict",
                "data": {"type": "video", "data": {"name": display_name, "file": uri}},
            }, 0
        if kind == "voice":
            return {"type": "dict", "data": {"type": "voiceurl", "data": uri}}, 0
        return {"type": "dict", "data": {"type": "imageurl", "data": uri}}, 0

    async def media(
        self,
        kind: str,
        path: Path,
        *,
        adapter_mode: str | None = None,
        file_name: str | None = None,
    ) -> tuple[dict, int]:
        mode = self.resolve_adapter_mode(adapter_mode)
        cap = self._capabilities(mode)
        display_name = _safe_filename(file_name or path.name, path.name)

        if kind == "voice" and mode == "qq_official":
            if not await asyncio.to_thread(is_qq_official_voice_format, path):
                kind = "file"

        if kind not in cap.media_kinds:
            raise UnsupportedMediaException(kind, mode)

        size = path.stat().st_size
        if size <= 0:
            raise ZeroSizeException()
        if size > self.cfg.max_size:
            raise SizeLimitException()

        if kind == "video" and mode == "qq_official":
            remuxed = await ensure_mp4_container(path)
            if remuxed != path:
                path = remuxed
                if not display_name.lower().endswith(".mp4"):
                    display_name = f"{Path(display_name).stem}.mp4"
            size = path.stat().st_size

        if (
            kind in ("video", "file")
            and cap.shared_paths
            and self.cfg.shared_media_paths
        ):
            resolved = path.resolve()
            if not resolved.is_relative_to(self.cfg.cache_dir.resolve()):
                raise ValueError("媒体不在插件缓存目录中")
            return self._build_remote_segment(kind, resolved.as_uri(), display_name)

        inline_limit = self._inline_limit(mode)
        if size <= inline_limit:
            return await self._build_inline_segment(kind, path, mode, display_name)

        if cap.stream_upload:
            if remote_uri := await self._upload_napcat_stream(path, display_name):
                return self._build_remote_segment(kind, remote_uri, display_name)

        if kind == "video" and getattr(self.cfg, "auto_compress_video", True):
            compressed = await compress_video_to_fit(path, inline_limit)
            if compressed is not None and compressed.stat().st_size <= inline_limit:
                return await self._build_inline_segment(
                    kind, compressed, mode, display_name
                )

        raise TransferLimitException(size, inline_limit)

    async def _parts(self, result, group, render, mode: str, state: dict[str, bool]):
        cap = self._capabilities(mode)
        if render:
            try:
                if path := await self.renderer.render_card(result):
                    yield await self.media("image", path, adapter_mode=mode)
            except Exception:
                logger.warning("预览卡片生成失败，继续发送正文", exc_info=True)
        for item in group.contents:
            if isinstance(item, TextContent):
                if item.text:
                    yield text(item.text), 0
                continue

            kind = self._item_media_kind(item, mode)
            if kind is not None and kind not in cap.media_kinds:
                _cancel_task_if_pending(item)
                state["unsupported_skipped"] = True
                logger.info(
                    "适配器 %s 不支持直接发送 %s，已跳过该媒体下载",
                    mode,
                    kind,
                )
                if self.cfg.show_download_fail_tip:
                    label = _MEDIA_KIND_LABELS.get(kind, "媒体")
                    yield text(f"当前适配器不支持直接发送{label}。"), 0
                if isinstance(item, GraphicsContent):
                    for caption in (item.text, item.alt):
                        if caption:
                            yield text(caption), 0
                continue

            try:
                path = await item.get_path()
                if isinstance(item, (ImageContent, GraphicsContent)):
                    part = await self.media("image", path, adapter_mode=mode)
                    state["media_prepared"] = True
                    yield part
                elif isinstance(item, (VideoContent, DynamicContent)):
                    part = await self.media(
                        "video",
                        await transcode_video_audio_to_lc(path),
                        adapter_mode=mode,
                    )
                    state["media_prepared"] = True
                    yield part
                elif isinstance(item, AudioContent):
                    audio_kind = kind or ("file" if self.cfg.audio_to_file else "voice")
                    part = await self.media(audio_kind, path, adapter_mode=mode)
                    state["media_prepared"] = True
                    yield part
                elif isinstance(item, FileContent):
                    part = await self.media(
                        "file",
                        path,
                        adapter_mode=mode,
                        file_name=item.name or path.name,
                    )
                    state["media_prepared"] = True
                    yield part
            except SizeLimitException:
                state["media_failed"] = True
                logger.warning(
                    "媒体超过配置大小上限（%s MB），已跳过",
                    self.cfg.source_max_size,
                )
                if self.cfg.show_download_fail_tip:
                    yield text(
                        f"媒体大小超过上限（{self.cfg.source_max_size} MB），已跳过。"
                    ), 0
            except DurationLimitException:
                state["media_failed"] = True
                logger.warning(
                    "媒体超过配置时长上限（%s 分钟），已跳过",
                    self.cfg.source_max_minute,
                )
                if self.cfg.show_download_fail_tip:
                    yield text(
                        f"媒体时长超过上限（{self.cfg.source_max_minute} 分钟），已跳过。"
                    ), 0
            except UnsupportedMediaException as exc:
                state["unsupported_skipped"] = True
                logger.info("当前适配器不支持该媒体类型：%s", exc)
                if self.cfg.show_download_fail_tip:
                    label = _MEDIA_KIND_LABELS.get(exc.kind, "该类型媒体")
                    yield text(f"当前适配器不支持发送{label}。"), 0
            except TransferLimitException as exc:
                state["media_failed"] = True
                logger.warning("媒体超过适配器传输限制：%s", exc)
                if self.cfg.show_download_fail_tip:
                    yield text(f"{exc}，已跳过。"), 0
            except DownloadLimitException as exc:
                state["media_failed"] = True
                logger.warning("媒体超过限制：%s", _safe_error_summary(exc))
                if self.cfg.show_download_fail_tip:
                    yield text("媒体超过限制，已跳过。"), 0
            except Exception as exc:
                state["media_failed"] = True
                logger.warning(
                    "获取媒体失败（%s）：%s",
                    type(exc).__name__,
                    _safe_error_summary(exc),
                )
                if self.cfg.show_download_fail_tip:
                    yield text("此项媒体获取失败。"), 0
            if isinstance(item, GraphicsContent):
                for caption in (item.text, item.alt):
                    if caption:
                        yield text(caption), 0

    async def _deliver(self, stream, bot_id, parts, merge, mode: str):
        """发送一组消息，返回 (是否至少成功一项, 是否全部成功)。"""

        cap = self._capabilities(mode)
        if merge and cap.forward and len(parts) > 1:
            nodes = [
                {"user_id": bot_id or "0", "nickname": "解析器", "segments": [p]}
                for p in parts
            ]
            if await self.send.forward(nodes, stream, timeout_ms=self.send_timeout_ms):
                return True, True
        # 不支持合并转发或转发失败时逐项发送，单项失败不中断后续项。
        any_sent = False
        complete = True
        for p in parts:
            if p["type"] == "text":
                ok = await self.send.text(
                    p["data"], stream, timeout_ms=self.send_timeout_ms
                )
            elif p["type"] == "image":
                ok = await self.send.image(
                    p["binary_data_base64"], stream, timeout_ms=self.send_timeout_ms
                )
            else:
                ok = await self.send.hybrid(
                    [p], stream, timeout_ms=self.send_timeout_ms
                )
            any_sent |= bool(ok)
            complete &= bool(ok)
        return any_sent, complete

    async def send_result(
        self,
        stream: str,
        bot_id: str,
        result: ParseResult,
        *,
        adapter_mode: str | None = None,
    ) -> bool:
        mode = self.resolve_adapter_mode(adapter_mode)
        cap = self._capabilities(mode)
        inline_limit = self._inline_limit(mode)

        groups = result.send_groups or [
            SendGroup(
                contents=[
                    *result.contents,
                    *(result.repost.contents if result.repost else []),
                ]
            )
        ]
        any_sent, failed = False, False
        state = {
            "media_failed": False,
            "unsupported_skipped": False,
            "media_prepared": False,
        }
        for group in groups:
            single_heavy = len(group.contents) == 1 and isinstance(
                group.contents[0],
                (VideoContent, DynamicContent, AudioContent, FileContent),
            )
            has_unsupported = any(
                (kind := self._item_media_kind(content, mode)) is not None
                and kind not in cap.media_kinds
                for content in group.contents
            )
            if group.render_card is not None:
                render = group.render_card
            else:
                render = has_unsupported or (
                    single_heavy and self.cfg.single_heavy_render_card
                )
            merge = (
                group.force_merge
                if group.force_merge is not None
                else len(group.contents) + int(render) >= self.cfg.forward_threshold
            )
            parts, batch_size = [], 0
            async for part, size in self._parts(
                result,
                group,
                render or (merge and group.render_card is not False),
                mode,
                state,
            ):
                if parts and (
                    not merge
                    or batch_size + size > inline_limit
                    or len(parts) >= 40
                ):
                    sent, complete = await self._deliver(
                        stream, bot_id, parts, merge, mode
                    )
                    any_sent |= sent
                    failed |= not complete
                    parts, batch_size = [], 0
                parts.append(part)
                batch_size += size
            if parts:
                sent, complete = await self._deliver(stream, bot_id, parts, merge, mode)
                any_sent |= sent
                failed |= not complete
        if failed and any_sent:
            logger.warning("部分消息发送失败，已跳过整段兜底以避免重复")
            return True
        if not any_sent:
            if state["media_prepared"]:
                # NapCat may deliver a slow video after the adapter already
                # reported a false or timed-out result. A URL fallback in this
                # window appears as a text message followed by the video.
                logger.warning("媒体发送状态未确认，已跳过文本链接兜底以避免重复消息")
                return any_sent
            if state["media_failed"] and not state["unsupported_skipped"]:
                # 媒体在下载或准备阶段失败且用户关闭了失败提示时，保持静默。
                return any_sent
            fallback = "\n".join(
                str(v)
                for v in (
                    result.header,
                    result.text or result.extra_info,
                    result.display_url,
                )
                if v
            )
            if fallback:
                return bool(
                    await self.send.text(
                        fallback, stream, timeout_ms=self.send_timeout_ms
                    )
                )
        return any_sent
