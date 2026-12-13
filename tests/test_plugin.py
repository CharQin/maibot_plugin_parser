"""Offline SDK integration tests. Run from the plugin directory: python -m unittest discover -s tests"""

import asyncio
import base64
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from maibot_sdk.context import PluginContext, PluginPaths
from PIL import Image

# Same package-style entry point as the Host, independent of the installation folder name.
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "parser_under_test", ROOT / "plugin.py", submodule_search_locations=[str(ROOT)]
)
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
spec.loader.exec_module(plugin)
from parser_under_test.core.clean import CacheCleaner
from parser_under_test.core.config import PluginConfig
from parser_under_test.core.data import (
    AudioContent,
    ImageContent,
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from parser_under_test.core.debounce import Debouncer
from parser_under_test.core.exception import (
    DownloadException,
    DownloadLimitException,
    DurationLimitException,
    SizeLimitException,
    UnsupportedMediaException,
)
from parser_under_test.core.incoming import detect_adapter_mode, incoming
from parser_under_test.core.reaction import EmojiLikeArbiter, ReactionContext
from parser_under_test.core.utils import first_url


def message(*segments, stream="group-session", group=True):
    return {
        "session_id": stream,
        "message_id": "123456",
        "timestamp": "1700000000.0",
        "platform": "qq",
        "account_id": "99",
        "message_info": {
            "group_info": {"group_id": "123"} if group else None,
            "user_info": {"user_id": "10"},
            "additional_config": {"self_id": "99"},
        },
        "raw_message": list(segments),
    }


def part(kind, data):
    return {"type": kind, "data": data}


class IncomingTests(unittest.TestCase):
    def test_text_and_mentions(self):
        msg = message(part("text", "BV1xx411c7mD"))
        self.assertIsNone(incoming(msg, require_at=True, read_reply=False))
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=False).text, "BV1xx411c7mD"
        )
        msg["raw_message"].append(part("at", {"target_user_id": "111"}))
        self.assertIsNone(incoming(msg, require_at=False, read_reply=False))
        msg["raw_message"].append(part("at", {"target_user_id": "99"}))
        captured = incoming(msg, require_at=True, read_reply=False)
        self.assertIsNotNone(captured)
        self.assertEqual(captured.message_id, "123456")
        self.assertEqual(captured.message_time, 1700000000)
        self.assertTrue(captured.is_group)
        msg["message_info"]["user_info"]["user_id"] = "99"
        self.assertIsNone(incoming(msg, require_at=False, read_reply=False))

    def test_cards_and_quoted_messages(self):
        card = {"meta": {"detail_1": {"qqdocurl": "https://b23.tv/example"}}}
        msg = message(
            part("text", "小程序"),
            part("reply", {"target_message_content": "BV1xx411c7mD"}),
        )
        msg["message_info"]["additional_config"]["platform_card_payloads"] = [
            {"payload": card}
        ]
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=False).text,
            "https://b23.tv/example",
        )
        msg = message(part("reply", {"target_message_content": "BV1xx411c7mD"}))
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=True).text, "BV1xx411c7mD"
        )
        msg = message(part("dict", {"type": "json", "data": card}))
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=False).text,
            "https://b23.tv/example",
        )

    def test_current_link_wins_over_quoted_text(self):
        msg = message(
            part("text", "看 https://b23.tv/current。后面"),
            part(
                "reply",
                {"target_message_content": "旧链接 https://b23.tv/old"},
            ),
        )
        captured = incoming(msg, require_at=False, read_reply=True)
        self.assertEqual(first_url(captured.text), "https://b23.tv/current")
        self.assertNotIn("old", captured.text)

    def test_url_trailing_chinese_punctuation_is_removed(self):
        self.assertEqual(
            first_url("看 https://b23.tv/example。后面还有字"),
            "https://b23.tv/example",
        )
        self.assertEqual(
            first_url("https://example.com/a_(b)。"),
            "https://example.com/a_(b)",
        )


class UtilityTests(unittest.TestCase):
    def test_debouncer_prunes_other_expired_sessions(self):
        debouncer = Debouncer(SimpleNamespace(debounce_interval=1))
        with patch(
            "parser_under_test.core.debounce.time.monotonic",
            side_effect=[100.0, 100.5, 102.0],
        ):
            self.assertFalse(debouncer.hit_link("s1", "a"))
            self.assertFalse(debouncer.hit_link("s2", "b"))
            self.assertFalse(debouncer.hit_link("s1", "a"))
        self.assertEqual(len(debouncer._cache), 1)

    def test_corrupt_state_and_invalid_timezone_fall_back(self):
        class FakeGeneral:
            timezone = "Invalid/Timezone"

            def model_dump(self):
                return {
                    "proxy": "",
                    "timezone": "Invalid/Timezone",
                    "source_max_minute": 15,
                    "source_max_size": 90,
                    "cache_retention_hours": 24,
                }

        class FakeSettings:
            general = FakeGeneral()

            def model_dump(self, exclude=None):
                del exclude
                return {}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "disabled_sessions.json").write_text("{broken", encoding="utf-8")
            cfg = PluginConfig(FakeSettings(), root)
            self.assertEqual(cfg.disabled, set())
            self.assertEqual(cfg.timezone.key, "Asia/Shanghai")
            cfg.set_session_enabled("session-1", False)
            self.assertEqual(
                (root / "disabled_sessions.json").read_text(encoding="utf-8"),
                '["session-1"]',
            )

    def test_cache_cleaner_keeps_recent_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "old.mp4"
            recent = root / "recent.mp4"
            old.write_bytes(b"old")
            recent.write_bytes(b"new")
            os.utime(old, (1, 1))
            cleaner = object.__new__(CacheCleaner)
            cleaner.cfg = SimpleNamespace(
                cache_dir=root,
                cache_retention_hours=1,
            )
            self.assertEqual(cleaner._clean_expired_files(), 1)
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())


class ReactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_bot_claims_reaction_and_continues(self):
        calls = []
        fetch_count = 0

        async def api_call(name, **kwargs):
            nonlocal fetch_count
            calls.append((name, kwargs))
            if name.endswith("fetch_emoji_like"):
                fetch_count += 1
                likes = [] if fetch_count == 1 else [{"tinyId": "99"}]
                return {"status": "ok", "data": {"emojiLikesList": likes}}
            return {"status": "ok"}

        with patch("parser_under_test.core.reaction.asyncio.sleep", AsyncMock()):
            won = await EmojiLikeArbiter(api_call).compete(
                ReactionContext(message_id=123, message_time=60, self_id=99)
            )

        self.assertTrue(won)
        set_calls = [
            args for name, args in calls if name.endswith("set_msg_emoji_like")
        ]
        self.assertEqual([args["emoji_id"] for args in set_calls], [289])

    async def test_other_bot_winning_feedback_skips_parse(self):
        calls = []
        feedback_fetches = 0

        async def api_call(name, **kwargs):
            nonlocal feedback_fetches
            calls.append((name, kwargs))
            if name.endswith("fetch_emoji_like"):
                emoji = kwargs["params"]["emojiId"]
                if emoji == "289":
                    fetch_count = len([c for c in calls if c[0] == name])
                    if fetch_count == 1:
                        return {"status": "ok", "data": {"emojiLikesList": []}}
                    return {
                        "status": "ok",
                        "data": {
                            "emojiLikesList": [
                                {"tinyId": "99"},
                                {"tinyId": "100"},
                            ]
                        },
                    }
                feedback_fetches += 1
                return {
                    "status": "ok",
                    "data": {"emojiLikesList": [{"tinyId": "100"}]},
                }
            return {"status": "ok"}

        with patch("parser_under_test.core.reaction.asyncio.sleep", AsyncMock()):
            won = await EmojiLikeArbiter(api_call).compete(
                ReactionContext(message_id=123, message_time=60, self_id=99)
            )

        self.assertFalse(won)
        self.assertEqual(feedback_fetches, 1)
        set_calls = [
            args for name, args in calls if name.endswith("set_msg_emoji_like")
        ]
        self.assertEqual([args["emoji_id"] for args in set_calls], [289])


class SdkIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []
        self.reject = set()

        async def rpc(method, plugin_id, payload, **kwargs):
            self.assertEqual(method, "cap.call")
            cap = payload["capability"]
            self.calls.append((cap, payload["args"]))
            return {"success": cap not in self.reject}

        self.p = plugin.create_plugin()
        self.p._set_context(
            PluginContext("local.media-parser", rpc, PluginPaths(self.root, self.root))
        )
        self.conf = self.p.build_default_config()
        self.conf["general"]["admins"] = ["qq:10"]
        self.conf["general"]["enable_emoji_reaction"] = False
        self.p.set_plugin_config(self.conf)
        await self.p.on_load()
        self.addAsyncCleanup(self.p.on_unload)

    async def reload(self):
        self.p.set_plugin_config(self.conf)
        await self.p.on_config_update("self", self.conf, "1.0.0")

    async def test_registration_and_all_platforms(self):
        self.assertEqual(
            set(self.p.runtime.parsers),
            {"bilibili", "douyin", "kuaishou", "weibo", "xhs", "xiaoheihe"},
        )
        self.assertEqual(
            {c["type"] for c in self.p.get_components()},
            {"COMMAND", "HOOK_HANDLER", "TOOL", "API"},
        )
        for key in self.conf.keys() - {"general", "plugin"}:
            self.conf[key]["enable"] = True
        await self.reload()
        self.assertEqual(len(self.p.runtime.parsers), 18)
        routes = {
            "https://www.acfun.cn/v/ac12345": "acfun",
            "https://icp.red/Abc123": "allcpp",
            "https://www.bilibili.com/video/BV1xx411c7mD": "bilibili",
            "https://v.douyin.com/AbC123/": "douyin",
            "https://www.instagram.com/p/AbC123/": "instagram",
            "https://v.kuaishou.com/AbC123": "kuaishou",
            "https://youtu.be/abcdefghijk": "metube",
            "https://music.163.com/#/song?id=123456": "ncm",
            "https://bbs.nga.cn/read.php?tid=123456": "nga",
            "https://h5.qzone.qq.com/ugc/share/?url=example": "qzone",
            "https://weixin.qq.com/sph/AbC123": "shipinhao",
            "https://www.tiktok.com/@user/video/123456789": "tiktok",
            "https://x.com/user/status/123456789": "twitter",
            "https://m.weibo.cn/status/AbC123": "weibo",
            "https://www.xiaohongshu.com/explore/abc123?xsec_token=xyz": "xhs",
            "https://www.xiaoheihe.cn/app/bbs/link/abc123": "xiaoheihe",
            "https://www.zhihu.com/question/123456": "zhihu",
        }
        for url, platform in routes.items():
            with self.subTest(url=url):
                found = self.p.runtime.find(url)
                self.assertIsNotNone(found)
                self.assertEqual(found[0].platform.name, platform)

    async def test_admin_scope_and_persistence(self):
        async def command(op, user="10", platform="qq", group_id="123"):
            await self.p.admin(
                stream_id="s",
                user_id=user,
                platform=platform,
                group_id=group_id,
                matched_groups={"operation": op},
            )

        await command("关闭解析", platform="other")
        self.assertTrue(self.p.runtime.cfg.allows("s"))
        await command("关闭解析")
        await self.reload()
        self.assertFalse(self.p.runtime.cfg.allows("s"))
        self.assertTrue(self.p.runtime.cfg.allows("other-session"))
        self.conf["general"]["blacklist"] = ["s"]
        await self.reload()
        await command("开启解析")
        self.assertFalse(self.p.runtime.cfg.allows("s"))
        await command("解析状态")
        self.assertIn("贴表情仲裁", self.calls[-1][1]["text"])
        self.assertIn("媒体发送超时", self.calls[-1][1]["text"])
        await command("登录B站")
        self.assertIn("私聊", self.calls[-1][1]["text"])
        self.assertIsNone(self.p.runtime.login_task)

    async def test_acfun_hook_to_real_sdk_send_without_network(self):
        self.conf["acfun"]["enable"] = True
        await self.reload()
        rt = self.p.runtime
        parser = rt.parsers["acfun"]
        video = rt.cfg.cache_dir / "clip.mp4"
        video.write_bytes(b"fixture-video")
        msg = message(part("text", "看这个 https://www.acfun.cn/v/ac12345"))

        async def deliver(msg):
            self.assertEqual(await self.p.auto_parse(msg), {"action": "continue"})
            await asyncio.gather(*list(rt.tasks))

        with (
            patch.object(
                parser,
                "parse_video_info",
                AsyncMock(return_value=("dummy", "测试", "简介", "", "2024-12-01")),
            ),
            patch.object(parser, "download_video", AsyncMock(return_value=video)),
            patch(
                "parser_under_test.core.sender.transcode_video_audio_to_lc",
                AsyncMock(return_value=video),
            ),
        ):
            await deliver(msg)
            await deliver(msg)
            self.assertEqual(len(self.calls), 1)
            cap, args = self.calls[0]
            self.assertEqual((cap, args["stream_id"]), ("send.hybrid", "group-session"))
            media = args["segments"][0]["data"]
            self.assertEqual(media["type"], "video")
            self.assertEqual(
                base64.b64decode(media["data"]["binary_data_base64"]), b"fixture-video"
            )
            msg["session_id"] = "other-session"
            await deliver(msg)
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(
                (await self.p.parse_media_url(url="not a link", stream_id="s"))[
                    "content"
                ],
                "未匹配到已启用的平台",
            )

    async def test_partial_send_failure_continues_without_fallback(self):
        rt = self.p.runtime
        result = ParseResult(
            platform=Platform("bilibili", "B站"),
            title="两项文本",
            text="正文",
            url="https://bilibili.com/BV1partial",
            send_groups=[
                SendGroup(
                    contents=[TextContent("第一项"), TextContent("第二项")],
                    force_merge=False,
                    render_card=False,
                )
            ],
        )
        with patch.object(
            rt.send,
            "text",
            AsyncMock(side_effect=[False, True]),
        ) as send_text:
            self.assertTrue(await rt.sender.send_result("s", "99", result))
        self.assertEqual(send_text.await_count, 2)

    async def test_media_send_failure_does_not_emit_url_fallback(self):
        rt = self.p.runtime
        video = rt.cfg.cache_dir / "slow.mp4"
        video.write_bytes(b"fixture-video")
        result = ParseResult(
            platform=Platform("bilibili", "B站"),
            title="慢视频",
            text="简介",
            url="https://bilibili.com/BV1slow",
            contents=[VideoContent(video)],
        )
        self.reject.add("send.hybrid")
        with patch(
            "parser_under_test.core.sender.transcode_video_audio_to_lc",
            AsyncMock(return_value=video),
        ):
            self.assertFalse(await rt.sender.send_result("s", "99", result))
        self.assertEqual([x[0] for x in self.calls], ["send.hybrid"])

    async def test_render_resources_and_forward_fallback(self):
        rt = self.p.runtime
        content = [TextContent("第一项"), TextContent("第二项")]
        result = ParseResult(
            platform=Platform("bilibili", "B站"),
            title="渲染测试",
            text="正文",
            send_groups=[
                SendGroup(contents=content, force_merge=True, render_card=False)
            ],
        )
        path = await rt.sender.renderer.render_card(result)
        with Image.open(path) as im:
            im.verify()
        self.reject.add("send.forward")
        self.assertTrue(await rt.sender.send_result("s", "99", result))
        self.assertEqual(
            [x[0] for x in self.calls], ["send.forward", "send.text", "send.text"]
        )
        self.assertEqual(
            self.calls[0][1]["messages"][0]["segments"], [part("text", "第一项")]
        )

    async def test_media_modes_and_limits(self):
        rt = self.p.runtime
        f = rt.cfg.cache_dir / "test.bin"
        f.write_bytes(b"abc")
        self.assertEqual(
            (await rt.sender.media("file", f))[0],
            part("file", {"name": f.name, "url": "base64://YWJj"}),
        )
        rt.cfg.adapter_mode = "qq_official"
        self.assertEqual(
            (await rt.sender.media("video", f))[0]["data"]["data"],
            {"name": f.name, "base64": "YWJj"},
        )
        rt.cfg.adapter_mode = "basic"
        with self.assertRaises(DownloadLimitException):
            await rt.sender.media("voice", f)
        rt.cfg.adapter_mode = "napcat"
        with patch("parser_under_test.core.sender.INLINE_BYTES", 2):
            with self.assertRaises(DownloadLimitException):
                await rt.sender.media("video", f)
            rt.cfg.shared_media_paths = True
            self.assertEqual(
                (await rt.sender.media("video", f))[0]["data"]["data"]["file"],
                f.as_uri(),
            )

    async def test_download_stream_uses_only_completed_cache(self):
        requests = []

        async def handle(request):
            requests.append(request.path)
            return web.Response(body=b"local-media")

        app = web.Application()
        app.router.add_get("/fixture", handle)
        async with TestServer(app) as server:
            downloader = self.p.runtime.parsers["bilibili"].downloader
            url = str(server.make_url("/fixture"))
            path = await downloader.download_file(url, file_name="local.bin")
            self.assertEqual(path.read_bytes(), b"local-media")
            self.assertEqual(
                await downloader.download_file(url, file_name="local.bin"), path
            )
            self.assertEqual(requests, ["/fixture"])
            self.assertFalse(list(path.parent.glob("*.part")))

    async def test_tool_and_plugin_api_respect_scope(self):
        self.conf["general"]["whitelist"] = ["allowed"]
        await self.reload()
        api = self.p.parse_and_send_api
        self.assertIn("未启用", (await api("BV1xx411c7mD", "allowed"))["content"])
        self.p.runtime.cfg.enable_plugin_api = True
        self.assertIn("未启用", (await api("BV1xx411c7mD", "not-allowed"))["content"])
        p = self.p.runtime.parsers["bilibili"]
        with patch.object(p, "parse", AsyncMock(return_value=p.result(title="仅文本"))):
            self.assertIn("已发送", (await api("BV1xx411c7mD", "allowed"))["content"])
            self.assertEqual(self.calls[-1][1]["stream_id"], "allowed")

    async def test_relative_redirect_is_resolved(self):
        async def handle(request):
            return web.Response(status=302, headers={"Location": "/final"})

        app = web.Application()
        app.router.add_get("/start", handle)

        async def final(request):
            return web.Response(text="ok")

        app.router.add_get("/final", final)
        async with TestServer(app) as server:
            parser = self.p.runtime.parsers["bilibili"]
            source = str(server.make_url("/start"))
            self.assertEqual(
                await parser.get_redirect_url(source),
                str(server.make_url("/final")),
            )

    async def test_bundled_ffmpeg_dependency(self):
        from parser_under_test.core.utils import get_ffmpeg_executable

        executable = Path(get_ffmpeg_executable())
        self.assertTrue(executable.is_file(), executable)

    async def test_reload_cancels_downloads_and_closes_session(self):
        d = self.p.runtime.parsers["bilibili"].downloader
        slow = d.start_task(asyncio.sleep(60))
        await self.reload()
        self.assertTrue(d.client.closed)
        self.assertTrue(slow.cancelled())

    async def test_napcat_stream_upload_sends_large_video_without_shared_paths(self):
        rt = self.p.runtime
        rt.cfg.adapter_mode = "napcat"
        rt.cfg.shared_media_paths = False
        video = rt.cfg.cache_dir / "big_clip.mp4"
        payload_bytes = b"0123456789"
        video.write_bytes(payload_bytes)

        stream_calls = []

        async def fake_api(name, **kwargs):
            stream_calls.append((name, kwargs))
            params = kwargs["params"]
            if params.get("is_complete"):
                return {
                    "status": "ok",
                    "retcode": 0,
                    "data": {
                        "status": "file_complete",
                        "file_path": "/app/napcat/temp/big_clip.mp4",
                    },
                }
            return {"status": "ok", "retcode": 0, "data": {"status": "chunk_received"}}

        rt.sender.api_call = fake_api
        with (
            patch("parser_under_test.core.sender.INLINE_BYTES", 4),
            patch("parser_under_test.core.sender.STREAM_CHUNK_BYTES", 3),
        ):
            seg, inline_size = await rt.sender.media("video", video)

        self.assertEqual(inline_size, 0)
        self.assertEqual(
            seg,
            {
                "type": "dict",
                "data": {
                    "type": "video",
                    "data": {
                        "name": "big_clip.mp4",
                        "file": "file:///app/napcat/temp/big_clip.mp4",
                    },
                },
            },
        )
        # 10 bytes / 3 bytes per chunk = 4 chunks + 1 completion call
        self.assertEqual(len(stream_calls), 5)
        self.assertEqual(stream_calls[0][0], "adapter.napcat.file.upload_file_stream")
        self.assertEqual(stream_calls[0][1]["params"]["total_chunks"], 4)
        self.assertTrue(stream_calls[0][1]["params"]["expected_sha256"])
        self.assertTrue(stream_calls[-1][1]["params"]["is_complete"])

    async def test_napcat_stream_failure_resets_and_falls_back_to_compression(self):
        rt = self.p.runtime
        rt.cfg.adapter_mode = "napcat"
        rt.cfg.auto_compress_video = True
        video = rt.cfg.cache_dir / "large.mp4"
        video.write_bytes(b"0123456789")
        small = rt.cfg.cache_dir / "large_fit.mp4"
        small.write_bytes(b"ok")

        seen = []

        async def failing_api(name, **kwargs):
            params = kwargs["params"]
            seen.append(params)
            if params.get("chunk_index") == 1:
                raise RuntimeError("stream unsupported")
            return {"status": "ok", "retcode": 0}

        rt.sender.api_call = failing_api
        with (
            patch("parser_under_test.core.sender.INLINE_BYTES", 4),
            patch("parser_under_test.core.sender.STREAM_CHUNK_BYTES", 3),
            patch(
                "parser_under_test.core.sender.compress_video_to_fit",
                AsyncMock(return_value=small),
            ),
        ):
            seg, inline_size = await rt.sender.media("video", video)

        self.assertEqual(inline_size, 2)
        self.assertEqual(
            base64.b64decode(seg["data"]["data"]["binary_data_base64"]), b"ok"
        )
        self.assertTrue(any(p.get("reset") is True for p in seen))

    async def test_fail_tip_toggles_control_media_and_parse_error_messages(self):
        rt = self.p.runtime

        async def fail_size():
            raise SizeLimitException()

        async def fail_duration():
            raise DurationLimitException()

        async def fail_download():
            raise DownloadException("boom")

        # 关闭媒体失败提示时，任何媒体获取失败都不向聊天发送报错消息。
        rt.cfg.show_download_fail_tip = False
        for coro_fn in (fail_size, fail_duration, fail_download):
            task = asyncio.create_task(coro_fn())
            result = ParseResult(
                platform=Platform("bilibili", "B站"),
                title="失败测试",
                url="https://bilibili.com/BV1fail",
                contents=[VideoContent(task)],
            )
            self.calls.clear()
            self.assertFalse(await rt.sender.send_result("s", "99", result))
            self.assertEqual(self.calls, [])

        # 开启媒体失败提示时，区分大小上限、时长上限和普通获取失败。
        rt.cfg.show_download_fail_tip = True
        expectations = [
            (fail_size, "大小超过上限"),
            (fail_duration, "时长超过上限"),
            (fail_download, "获取失败"),
        ]
        for coro_fn, keyword in expectations:
            task = asyncio.create_task(coro_fn())
            result = ParseResult(
                platform=Platform("bilibili", "B站"),
                title="失败测试",
                url="https://bilibili.com/BV1fail",
                contents=[VideoContent(task)],
            )
            self.calls.clear()
            self.assertTrue(await rt.sender.send_result("s", "99", result))
            self.assertEqual(len(self.calls), 1)
            self.assertIn(keyword, self.calls[0][1]["text"])

        # 关闭解析失败提示时，自动解析抛出异常也不向聊天发送报错消息。
        rt.cfg.show_parse_fail_tip = False
        parser = rt.parsers["bilibili"]
        found = rt.find("BV1xx411c7mD")
        self.calls.clear()
        with patch.object(parser, "parse", AsyncMock(side_effect=RuntimeError("net"))):
            await rt.parse_and_send("s", "99", found, automatic=True)
        self.assertEqual(self.calls, [])

    async def test_builtin_adapters_detection_and_sending(self):
        rt = self.p.runtime
        rt.cfg.adapter_mode = "auto"

        # 1. 检测内置适配器模式
        self.assertEqual(
            detect_adapter_mode("qq", {"qq_official_user_openid": "abc"}),
            "qq_official",
        )
        self.assertEqual(detect_adapter_mode("qq", {"self_id": "123"}), "napcat")
        self.assertEqual(detect_adapter_mode("telegram", {}), "telegram")
        self.assertEqual(detect_adapter_mode("weixin_clawbot", {}), "weixin_clawbot")

        # 2. Telegram：支持解析转发消息里的链接；图集走 forward 相册；视频自动改发预览卡片并取消下载
        tg_msg = {
            "session_id": "telegram_private_1",
            "message_id": "100:200",
            "timestamp": "1700000000",
            "platform": "telegram",
            "account_id": "bot1",
            "message_info": {"user_info": {"user_id": "42"}, "additional_config": {}},
            "raw_message": [
                {
                    "type": "forward",
                    "data": [
                        {
                            "user_id": "77",
                            "content": [
                                {"type": "text", "data": "看 https://b23.tv/tgfwd"}
                            ],
                        }
                    ],
                }
            ],
        }
        tg_in = incoming(tg_msg, require_at=False, read_reply=False)
        self.assertIsNotNone(tg_in)
        self.assertEqual(tg_in.adapter_mode, "telegram")
        self.assertIn("https://b23.tv/tgfwd", tg_in.text)

        pending_video = asyncio.create_task(asyncio.sleep(60))
        rt.cfg.show_download_fail_tip = False
        tg_result = ParseResult(
            platform=Platform("bilibili", "B站"),
            title="Telegram 视频测试",
            text="简介",
            url="https://bilibili.com/BV1tg",
            contents=[VideoContent(pending_video)],
        )
        self.calls.clear()
        self.assertTrue(
            await rt.sender.send_result(
                "telegram_private_1", "bot1", tg_result, adapter_mode="telegram"
            )
        )
        await asyncio.sleep(0)
        self.assertTrue(pending_video.cancelled())
        self.assertEqual([c[0] for c in self.calls], ["send.image"])

        # Telegram 多图走 send.forward（由 telegram_adapter 合并为相册）
        img1 = rt.cfg.cache_dir / "tg1.jpg"
        img2 = rt.cfg.cache_dir / "tg2.jpg"
        Image.new("RGB", (16, 16), "red").save(img1)
        Image.new("RGB", (16, 16), "blue").save(img2)
        tg_album = ParseResult(
            platform=Platform("xhs", "小红书"),
            title="图集",
            send_groups=[
                SendGroup(
                    contents=[ImageContent(img1), ImageContent(img2)],
                    render_card=False,
                )
            ],
        )
        self.calls.clear()
        self.assertTrue(
            await rt.sender.send_result(
                "telegram_private_1", "bot1", tg_album, adapter_mode="telegram"
            )
        )
        self.assertEqual([c[0] for c in self.calls], ["send.forward"])

        # 3. 微信 ClawBot：不支持 forward 与语音，逐项发送图片
        wx_result = ParseResult(
            platform=Platform("xhs", "小红书"),
            title="微信图集",
            send_groups=[
                SendGroup(
                    contents=[ImageContent(img1), ImageContent(img2)],
                    render_card=False,
                )
            ],
        )
        self.calls.clear()
        self.assertTrue(
            await rt.sender.send_result(
                "weixin_clawbot_private_1",
                "wx1",
                wx_result,
                adapter_mode="weixin_clawbot",
            )
        )
        self.assertEqual([c[0] for c in self.calls], ["send.image", "send.image"])
        with self.assertRaises(UnsupportedMediaException):
            await rt.sender.media("voice", img1, adapter_mode="weixin_clawbot")

        # 4. QQ 官方：非 SILK/MP3/WAV/OGG 语音自动降级为 file，不发 forward
        flac = rt.cfg.cache_dir / "track.flac"
        flac.write_bytes(b"fLaC0000")
        seg, _ = await rt.sender.media("voice", flac, adapter_mode="qq_official")
        self.assertEqual(seg["type"], "file")
        self.assertEqual(seg["data"]["name"], "track.flac")
        self.assertIn("base64", seg["data"])

    async def test_reaction_fallback_to_get_emoji_likes(self):
        calls = []

        async def api_call(name, **kwargs):
            calls.append(name)
            if name.endswith("fetch_emoji_like"):
                raise RuntimeError("unsupported")
            if name.endswith("get_emoji_likes"):
                return {"status": "ok", "data": {"likes": [{"user_id": "99"}]}}
            return {"status": "ok"}

        with patch("parser_under_test.core.reaction.asyncio.sleep", AsyncMock()):
            won = await EmojiLikeArbiter(api_call).compete(
                ReactionContext(message_id=123, message_time=60, self_id=99)
            )
        self.assertFalse(won)
        self.assertIn("adapter.napcat.message.get_emoji_likes", calls)

    async def test_douyin_probe_prefers_variant_within_max_size(self):
        from parser_under_test.core.parsers.douyin import DouyinParser

        rt = self.p.runtime
        parser: DouyinParser = rt.parsers["douyin"]
        rt.cfg.max_size = 50 * 1024 * 1024

        class FakeResp:
            def __init__(self, size, url):
                self.status = 206
                self.headers = {"Content-Range": f"bytes 0-1/{size}"}
                self.url = url

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        sizes = {
            "1080p": 120 * 1024 * 1024,
            "720p": 40 * 1024 * 1024,
            "540p": 18 * 1024 * 1024,
            "360p": 8 * 1024 * 1024,
        }

        def fake_get(url, **kwargs):
            for ratio, sz in sizes.items():
                if f"ratio={ratio}" in url:
                    return FakeResp(sz, f"https://cdn.example/{ratio}.mp4")
            raise AssertionError(url)

        with patch.object(parser.session, "get", side_effect=fake_get):
            probed = await parser.probe_video_url("vid123", "https://www.iesdouyin.com/")
        self.assertEqual(probed.url, "https://cdn.example/720p.mp4")
        self.assertEqual(probed.size, 40 * 1024 * 1024)

    async def test_ncm_rejects_ssrf_userinfo_and_scopes_cookies(self):
        from parser_under_test.core.exception import ParseException
        from parser_under_test.core.parsers.ncm import validate_ncm_url

        self.conf["ncm"]["enable"] = True
        self.conf["ncm"]["cookies"] = "MUSIC_U=secret_token"
        await self.reload()
        rt = self.p.runtime
        ncm = rt.parsers["ncm"]

        # 含 userinfo 的伪造链接不会被路由匹配，也不会通过主机校验。
        self.assertIsNone(rt.find("http://music.126.net@127.0.0.1:8080/secret.mp3"))
        for bad_url in (
            "http://music.126.net@127.0.0.1:8080/secret.mp3",
            "https://music.126.net.evil.com/a.mp3",
            "http://127.0.0.1/a.mp3",
            "file:///etc/passwd",
            "https://m7.music.126.net:8080/a.mp3",
        ):
            with self.assertRaises(ParseException):
                validate_ncm_url(bad_url, allowed_suffixes=("music.126.net",))

        # self.headers / _media_headers 绝不携带 Cookie；仅 https://music.163.com 接口带 Cookie。
        self.assertNotIn("cookie", ncm.headers)
        self.assertNotIn("Cookie", ncm.headers)
        self.assertNotIn("Cookie", ncm._media_headers())
        self.assertEqual(
            ncm._auth_headers("https://music.163.com/api/song/detail/?id=1")["Cookie"],
            "MUSIC_U=secret_token",
        )
        with self.assertRaises(ParseException):
            ncm._auth_headers("https://m7.music.126.net/a.mp3")
        with self.assertRaises(ParseException):
            ncm._auth_headers("http://music.163.com/api/song/detail/?id=1")

        # 重定向到非网易云主机时必须被拦截。
        class RedirectResp:
            status = 302
            headers = {"Location": "http://127.0.0.1:8080/internal"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        with (
            patch(
                "parser_under_test.core.parsers.ncm._ensure_public_dns",
                AsyncMock(return_value=None),
            ),
            patch.object(ncm.session, "get", return_value=RedirectResp()),
        ):
            with self.assertRaises(ParseException):
                await ncm._resolve_safe_media_url(
                    "https://m7.music.126.net/test.mp3",
                    initial_allowed_suffixes=("music.126.net",),
                    redirect_allowed_suffixes=("music.126.net",),
                )


if __name__ == "__main__":
    unittest.main()
