"""Offline SDK integration tests. Run from the plugin directory: python -m unittest discover -s tests"""

import asyncio
import base64
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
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
from parser_under_test.core.data import (
    ParseResult,
    Platform,
    SendGroup,
    TextContent,
    VideoContent,
)
from parser_under_test.core.exception import DownloadLimitException
from parser_under_test.core.incoming import incoming
from parser_under_test.core.reaction import EmojiLikeArbiter, ReactionContext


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
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=True).text, "BV1xx411c7mD"
        )
        msg = message(part("dict", {"type": "json", "data": card}))
        self.assertEqual(
            incoming(msg, require_at=False, read_reply=False).text,
            "https://b23.tv/example",
        )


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
        self.assertEqual(
            self.p.runtime.find("https://youtu.be/abc")[0].platform.name, "metube"
        )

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


if __name__ == "__main__":
    unittest.main()
