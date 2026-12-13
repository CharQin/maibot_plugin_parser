"""MaiBot 1.4.x / SDK 2.x entry point.

Adapted from Zhalstar's AstrBot media parser:
https://github.com/Zhalstar/astrbot_plugin_parser
This is an unofficial MaiBot port; see NOTICE and README.md for attribution.
"""

import asyncio
import base64
from contextlib import AsyncExitStack

from maibot_sdk import API, Command, HookHandler, MaiBotPlugin, Tool
from maibot_sdk.types import HookMode, ToolParameterInfo, ToolParamType

from .core.clean import CacheCleaner
from .core.config import PluginConfig
from .core.debounce import Debouncer
from .core.download import Downloader
from .core.incoming import detect_adapter_mode, incoming
from .core.log import logger
from .core.parsers import BaseParser
from .core.reaction import EmojiLikeArbiter, ReactionContext
from .core.render import Renderer
from .core.sender import MessageSender
from .core.utils import URL_RE, LimitedSizeDict
from .settings import Settings

_ADAPTER_MODE_LABELS = {
    "auto": "自动识别",
    "napcat": "NapCat / OneBot",
    "qq_official": "QQ 官方",
    "telegram": "Telegram",
    "weixin_clawbot": "微信 ClawBot",
    "basic": "基础模式",
}


class ParserRuntime:
    def __init__(self, cfg, send, api):
        self.cfg = cfg
        self.send = send
        self.reaction = EmojiLikeArbiter(api)
        self.resources = AsyncExitStack()
        self.tasks = set()
        self.login_task = None
        self.parsers = {}
        self.patterns = []
        self.debouncer = Debouncer(cfg)
        self.sender = MessageSender(cfg, Renderer(cfg), send, api_call=api)
        self.stream_adapters: LimitedSizeDict[str, str] = LimitedSizeDict(max_size=512)
        self.slots = asyncio.Semaphore(3)

    async def start(self):
        await asyncio.to_thread(Renderer.load_resources)
        downloader = Downloader(self.cfg)
        self.resources.push_async_callback(downloader.close)
        for cls in BaseParser.get_all_subclass():
            name = cls.platform.name
            if name not in self.cfg.enabled_platforms:
                continue
            parser = self.parsers[name] = cls(self.cfg, downloader)
            self.resources.push_async_callback(parser.close_session)
            self.patterns.extend((kw, pat, parser) for kw, pat in cls._key_patterns)
        # MeTube 是主动启用的 YouTube 替代后端。同长关键词时优先选择它。
        self.patterns.sort(
            key=lambda row: (-len(row[0]), row[2].platform.name != "metube")
        )
        self.resources.push_async_callback(CacheCleaner(self.cfg).stop)
        logger.info("已启用解析平台：%s", "、".join(self.parsers) or "无")

    def find(self, text):
        for key, pattern, parser in self.patterns:
            if key in text and (match := pattern.search(text)):
                return parser, key, match
        return None

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and (error := t.exception()):
                logger.warning("后台操作失败：%s", type(error).__name__)

        task.add_done_callback(done)
        return task

    async def close(self):
        pending = list(self.tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self.resources.aclose()

    async def parse_and_send(
        self,
        stream,
        bot_id,
        found,
        *,
        automatic,
        reaction=None,
        adapter_mode=None,
    ):
        parser, key, match = found
        async with self.slots:
            if not self.cfg.allows(stream):
                return "当前会话未启用解析"
            effective_mode = self.sender.resolve_adapter_mode(
                adapter_mode or self.stream_adapters.get(stream)
            )
            if (
                automatic
                and reaction is not None
                and self.cfg.enable_emoji_reaction
                and effective_mode == "napcat"
                and not await self.reaction.compete(reaction)
            ):
                return "已由其他机器人处理"
            if automatic and self.debouncer.hit_link(stream, match[0]):
                return "已跳过重复链接"
            result = None
            try:
                result = await parser.parse(key, match)
                if not self.cfg.allows(stream):
                    return "当前会话未启用解析"
                if automatic and self.debouncer.hit_resource(
                    stream, result.get_resource_id()
                ):
                    return "已跳过重复资源"
                if not result.url:
                    result.url = next(
                        (
                            u[0]
                            for u in URL_RE.finditer(match.string)
                            if u.start() <= match.start() < u.end()
                        ),
                        None,
                    )
                ok = await self.sender.send_result(
                    stream, bot_id, result, adapter_mode=effective_mode
                )
                return "已发送解析结果" if ok else "未能发送解析结果"
            except Exception as exc:
                # 站点异常可能带签名 URL 或凭证，不把原始异常转发到聊天。
                logger.warning(
                    "%s 解析或发送失败：%s", parser.platform.name, type(exc).__name__
                )
                show_parse_tip = getattr(
                    self.cfg, "show_parse_fail_tip", self.cfg.show_download_fail_tip
                )
                if automatic and show_parse_tip:
                    if result is None:
                        await self.send.text(
                            f"{parser.platform.display_name}解析失败，请检查链接或稍后重试。",
                            stream,
                        )
                    else:
                        logger.warning("解析结果发送异常，已跳过重复失败提示")
                return "解析失败，请检查链接、网络或平台登录状态"


class MediaParserPlugin(MaiBotPlugin):
    config_model = Settings

    def __init__(self):
        super().__init__()
        self.runtime = None
        self.lifecycle = asyncio.Lock()

    async def _replace(self, enabled):
        async with self.lifecycle:
            old, self.runtime = self.runtime, None
            if old is not None:
                await old.close()
            if not enabled:
                return
            rt = ParserRuntime(
                PluginConfig(self.config, self.ctx.paths.data_dir),
                self.ctx.send,
                self.ctx.api.call,
            )
            try:
                await rt.start()
            except BaseException:
                await rt.close()
                raise
            self.runtime = rt

    async def on_load(self):
        await self._replace(self.config.plugin.enabled)

    async def on_unload(self):
        await self._replace(False)

    async def on_config_update(self, scope, config_data, version):
        if scope == "self":
            await self.on_load()

    @HookHandler(
        "chat.receive.after_process",
        name="auto_parse",
        mode=HookMode.OBSERVE,
        description="识别用户发送的媒体链接与分享卡片，不拦截聊天",
    )
    async def auto_parse(self, message=None, **kwargs):
        rt = self.runtime
        if (
            rt
            and isinstance(message, dict)
            and rt.cfg.allows(message.get("session_id"))
        ):
            msg = incoming(
                message,
                require_at=rt.cfg.require_at_in_group,
                read_reply=rt.cfg.enable_reply_parse,
            )
            if msg:
                rt.stream_adapters[msg.stream] = msg.adapter_mode
            if msg and (found := rt.find(msg.text)) and len(rt.tasks) < 24:
                reaction = None
                effective_mode = rt.sender.resolve_adapter_mode(msg.adapter_mode)
                if (
                    effective_mode == "napcat"
                    and msg.is_group
                    and msg.message_id
                    and msg.message_time
                ):
                    try:
                        reaction = ReactionContext(
                            message_id=int(msg.message_id),
                            message_time=msg.message_time,
                            self_id=int(msg.bot_id),
                        )
                    except (TypeError, ValueError):
                        reaction = None
                rt.spawn(
                    rt.parse_and_send(
                        msg.stream,
                        msg.bot_id,
                        found,
                        automatic=True,
                        reaction=reaction,
                        adapter_mode=msg.adapter_mode,
                    )
                )
        return {"action": "continue"}

    @Command(
        "parser_admin",
        pattern=r"^/?(?P<operation>开启解析|关闭解析|解析状态|登录[Bb]站|blogin)\s*$",
        description="管理员：查看会话 ID、开关解析或私聊扫码登录B站",
    )
    async def admin(
        self,
        stream_id="",
        platform="",
        user_id="",
        group_id="",
        matched_groups=None,
        is_local_operator=False,
        **kwargs,
    ):
        rt = self.runtime
        if not rt or not stream_id:
            return False, "插件未启用或缺少会话", True
        op = (matched_groups or {}).get("operation")
        if not (is_local_operator is True or f"{platform}:{user_id}" in rt.cfg.admins):
            reply = "没有解析插件的管理权限"
        elif op == "解析状态":
            configured_mode = rt.cfg.adapter_mode
            detected_mode = rt.stream_adapters.get(stream_id) or detect_adapter_mode(
                platform, stream_id=stream_id
            )
            effective_mode = rt.sender.resolve_adapter_mode(detected_mode)
            mode_text = _ADAPTER_MODE_LABELS.get(configured_mode, configured_mode)
            if configured_mode == "auto":
                eff_label = _ADAPTER_MODE_LABELS.get(effective_mode, effective_mode)
                mode_text = f"{mode_text}（当前：{eff_label}）"
            show_parse_tip = getattr(
                rt.cfg, "show_parse_fail_tip", rt.cfg.show_download_fail_tip
            )
            reply = (
                f"当前会话：{stream_id}\n"
                f"解析：{'开启' if rt.cfg.allows(stream_id) else '关闭'}\n"
                f"适配器：{mode_text}\n"
                f"已启用平台：{len(rt.parsers)} 个\n"
                f"贴表情仲裁：{'开启' if rt.cfg.enable_emoji_reaction else '关闭'}\n"
                f"媒体失败提示：{'开启' if rt.cfg.show_download_fail_tip else '关闭'}｜"
                f"解析失败提示：{'开启' if show_parse_tip else '关闭'}\n"
                f"媒体发送超时：{rt.cfg.send_timeout} 秒"
            )
        elif op in ("开启解析", "关闭解析"):
            rt.cfg.set_session_enabled(stream_id, op == "开启解析")
            reply = (
                "当前会话的解析已关闭"
                if op == "关闭解析"
                else (
                    "当前会话的解析已开启"
                    if rt.cfg.allows(stream_id)
                    else "会话开关已开启，但仍受配置中的黑白名单限制"
                )
            )
        elif op in ("登录B站", "登录b站", "blogin"):
            if group_id:
                reply = "请私聊使用此命令，不在群内发送登录二维码"
            elif "bilibili" not in rt.parsers:
                reply = "B站解析器未启用"
            elif rt.login_task and not rt.login_task.done():
                reply = "已在等待扫码，请先完成当前登录"
            else:
                rt.login_task = rt.spawn(self._bili_login(rt, stream_id))
                reply = "正在获取B站登录二维码"
        else:
            return False, "未知命令", True
        await self.ctx.send.text(reply, stream_id)
        return True, reply, True

    async def _bili_login(self, rt, stream):
        try:
            login = rt.parsers["bilibili"].login
            image = base64.b64encode(await login.login_with_qrcode()).decode("ascii")
            if not await rt.send.image(image, stream):
                raise RuntimeError("二维码发送失败")
            async for tip in login.check_qr_state():
                await rt.send.text(tip, stream)
        except Exception as exc:
            logger.warning("扫码登录失败：%s", type(exc).__name__)
            await rt.send.text("B站扫码登录失败，请重新发起登录。", stream)

    @Tool(
        "parse_media_url",
        timeout_ms=900_000,
        description="解析用户提供的媒体链接并发送到当前聊天",
        parameters=[
            ToolParameterInfo(
                name="url",
                param_type=ToolParamType.STRING,
                description="媒体分享链接或BV号",
                required=True,
            )
        ],
    )
    async def parse_media_url(self, url="", stream_id="", **kwargs):
        rt = self.runtime
        if not rt or not rt.cfg.allows(stream_id):
            return {"content": "当前会话未启用解析"}
        found = rt.find(url) if isinstance(url, str) else None
        if not found:
            return {"content": "未匹配到已启用的平台"}
        if len(rt.tasks) >= 24:
            return {"content": "解析队列已满，请稍后重试"}
        platform = str(kwargs.get("platform") or "")
        detected_mode = rt.stream_adapters.get(stream_id) or (
            detect_adapter_mode(platform, stream_id=stream_id)
            if (platform or stream_id)
            else None
        )
        return {
            "content": await rt.spawn(
                rt.parse_and_send(
                    stream_id,
                    "",
                    found,
                    automatic=False,
                    adapter_mode=detected_mode,
                )
            )
        }

    @API(
        "parse_and_send",
        description="解析并发送到允许的麦麦会话",
        version="1",
        public=True,
        timeout_ms=900_000,
    )
    async def parse_and_send_api(self, url: str, stream_id: str):
        # 跨插件 RPC 不传递 ParseResult（内部包含文件对象和异步任务）。
        if not self.runtime or not self.runtime.cfg.enable_plugin_api:
            return {"content": "跨插件解析接口未启用"}
        return await self.parse_media_url(url=url, stream_id=stream_id)


def create_plugin():
    return MediaParserPlugin()
