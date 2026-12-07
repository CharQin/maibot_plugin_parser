"""Convert parser results into MaiBot message segments (no local paths by default)."""

import asyncio
import base64
from pathlib import Path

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
from .exception import DownloadLimitException
from .log import logger
from .render import Renderer
from .utils import transcode_video_audio_to_lc

# Host RPC frames are bounded. Leave room for gateway metadata and base64 expansion.
INLINE_BYTES = 16 * 1024 * 1024


def text(value: str) -> dict:
    return {"type": "text", "data": value}


class MessageSender:
    def __init__(self, config: PluginConfig, renderer: Renderer, send):
        self.cfg = config
        self.renderer = renderer
        self.send = send

    @property
    def send_timeout_ms(self) -> int:
        """Keep media RPCs alive longer than the host's 30-second default."""

        return max(1000, int(float(self.cfg.send_timeout) * 1000))

    async def media(self, kind: str, path: Path) -> tuple[dict, int]:
        mode = self.cfg.adapter_mode
        size = path.stat().st_size
        if not size or size > self.cfg.max_size:
            raise DownloadLimitException()
        if (
            kind in ("video", "file")
            and mode == "napcat"
            and self.cfg.shared_media_paths
        ):
            resolved = path.resolve()
            if not resolved.is_relative_to(self.cfg.cache_dir.resolve()):
                raise ValueError("媒体不在插件缓存目录中")
            if kind == "file":
                return {
                    "type": "file",
                    "data": {"name": path.name, "url": resolved.as_uri()},
                }, 0
            payload = {"name": path.name, "file": resolved.as_uri()}
            return {"type": "dict", "data": {"type": kind, "data": payload}}, 0
        if size > INLINE_BYTES or (mode == "basic" and kind != "image"):
            raise DownloadLimitException()
        encoded = await asyncio.to_thread(
            lambda: base64.b64encode(path.read_bytes()).decode("ascii")
        )
        if kind in ("image", "voice"):
            return {"type": kind, "binary_data_base64": encoded}, size
        if mode == "qq_official":
            payload = {"name": path.name, "base64": encoded}
            if kind == "file":
                return {"type": "file", "data": payload}, size
        elif kind == "video":
            payload = {"name": path.name, "binary_data_base64": encoded}
        else:
            return {
                "type": "file",
                "data": {"name": path.name, "url": "base64://" + encoded},
            }, size
        return {"type": "dict", "data": {"type": kind, "data": payload}}, size

    async def _parts(self, result, group, render):
        if render:
            try:
                if path := await self.renderer.render_card(result):
                    yield await self.media("image", path)
            except Exception:
                logger.warning("预览卡片生成失败，继续发送正文", exc_info=True)
        for item in group.contents:
            if isinstance(item, TextContent):
                if item.text:
                    yield text(item.text), 0
                continue
            try:
                path = await item.get_path()
                if isinstance(item, (ImageContent, GraphicsContent)):
                    yield await self.media("image", path)
                elif isinstance(item, (VideoContent, DynamicContent)):
                    yield await self.media(
                        "video", await transcode_video_audio_to_lc(path)
                    )
                elif isinstance(item, AudioContent):
                    yield await self.media(
                        "file" if self.cfg.audio_to_file else "voice", path
                    )
                elif isinstance(item, FileContent):
                    yield await self.media("file", path)
            except DownloadLimitException:
                if self.cfg.show_download_fail_tip:
                    yield text("媒体超过限制或此适配器不支持该类型。"), 0
            except Exception as exc:
                logger.warning("获取媒体失败：%s", type(exc).__name__)
                if self.cfg.show_download_fail_tip:
                    yield text("此项媒体获取失败。"), 0
            if isinstance(item, GraphicsContent):
                for caption in (item.text, item.alt):
                    if caption:
                        yield text(caption), 0

    async def _deliver(self, stream, bot_id, parts, merge):
        """发送一组消息，返回 (是否至少成功一项, 是否全部成功)。"""

        if merge and self.cfg.adapter_mode == "napcat" and len(parts) > 1:
            nodes = [
                {"user_id": bot_id or "0", "nickname": "解析器", "segments": [p]}
                for p in parts
            ]
            if await self.send.forward(nodes, stream, timeout_ms=self.send_timeout_ms):
                return True, True
        # 官方 QQ 不支持合并转发；逐项发送时即使某项失败也继续尝试后续项。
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

    async def send_result(self, stream: str, bot_id: str, result: ParseResult) -> bool:
        groups = result.send_groups or [
            SendGroup(
                contents=[
                    *result.contents,
                    *(result.repost.contents if result.repost else []),
                ]
            )
        ]
        any_sent, failed = False, False
        for group in groups:
            single_heavy = len(group.contents) == 1 and isinstance(
                group.contents[0],
                (VideoContent, DynamicContent, AudioContent, FileContent),
            )
            render = (
                group.render_card
                if group.render_card is not None
                else single_heavy and self.cfg.single_heavy_render_card
            )
            merge = (
                group.force_merge
                if group.force_merge is not None
                else len(group.contents) + int(render) >= self.cfg.forward_threshold
            )
            parts, batch_size = [], 0
            async for part, size in self._parts(
                result, group, render or (merge and group.render_card is not False)
            ):
                if parts and (
                    not merge or batch_size + size > INLINE_BYTES or len(parts) >= 40
                ):
                    sent, complete = await self._deliver(stream, bot_id, parts, merge)
                    any_sent |= sent
                    failed |= not complete
                    parts, batch_size = [], 0
                parts.append(part)
                batch_size += size
            if parts:
                sent, complete = await self._deliver(stream, bot_id, parts, merge)
                any_sent |= sent
                failed |= not complete
        if failed and any_sent:
            logger.warning("部分消息发送失败，已跳过整段兜底以避免重复")
            return True
        if not any_sent:
            has_media = any(
                isinstance(
                    content,
                    (
                        ImageContent,
                        VideoContent,
                        DynamicContent,
                        AudioContent,
                        FileContent,
                    ),
                )
                for group in groups
                for content in group.contents
            )
            if has_media:
                # NapCat may deliver a slow video after the adapter already
                # reported a false or timed-out result. A URL fallback in this
                # window appears as a text message followed by the video.
                logger.warning("媒体发送状态未确认，已跳过文本链接兜底以避免重复消息")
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
