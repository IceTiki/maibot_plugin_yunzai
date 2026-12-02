"""Verify SnowLuma phrase media recovery and native send payloads."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from yunzai.chat_tools import API, ChatTools, phrase_parts
from yunzai.store import Store
from yunzai.transport import Target


class PhraseMediaTests(unittest.IsolatedAsyncioTestCase):
    target = Target("qq", "90001", "90002", "90003", "", "group")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "state.sqlite")
        self.tools = ChatTools(self.store)
        self.queued = []
        self.plugin = SimpleNamespace(
            config=SimpleNamespace(
                owners=[self.target.user],
                keyword_replies=True,
                groups=[],
                add_reply=False,
                add_at=False,
                add_recall=0,
                peer_cache="",
                mounted_cache="",
            ),
            ctx=SimpleNamespace(api=SimpleNamespace(call=AsyncMock())),
            status=SimpleNamespace(record=Mock()),
            enabled_for=lambda *_: True,
            group_options=lambda *_: {},
            deliver=AsyncMock(),
            enqueue=lambda _, operation: self.queued.append(operation),
        )

    async def handle(self, text, parts=(), message_id=""):
        return await self.tools.handle(
            self.plugin, self.target, text, list(parts), message_id
        )

    async def drain(self):
        while self.queued:
            await self.queued.pop(0)()

    async def test_capture_and_replay_native_face_video_and_image_in_order(self):
        raw = [
            {"type": "text", "data": {"text": "例子"}},
            {"type": "face", "data": {"id": 178, "unused": "discard"}},
            {"type": "image", "data": {"file": "expired.png"}},
            {
                "type": "video",
                "data": {
                    "file": "example.mp4",
                    "url": "https://multimedia.nt.qq.com.cn/download?token=fixture",
                },
            },
        ]
        self.plugin.ctx.api.call.side_effect = [
            {"group_id": 90003, "sender": {"user_id": 90002}, "message": raw},
            {"retcode": 0, "data": {"message_id": 60001}},
        ]
        self.assertTrue(await self.handle("#添加例子"))
        with patch("yunzai.chat_tools.download_qq_file", return_value=b"video") as read:
            self.assertTrue(
                await self.handle(
                    "例子[表情][视频]",
                    [
                        {"type": "text", "data": "例子"},
                        {"type": "text", "data": "👍"},
                        {"type": "image", "binary_data_base64": "aW1hZ2U="},
                        {"type": "text", "data": "[视频] 文件: example.mp4"},
                    ],
                    "-60002",
                )
            )
        read.assert_called_once_with(raw[-1]["data"]["url"])
        self.assertTrue(await self.handle("#结束添加"))
        self.tools = ChatTools(self.store)
        self.assertTrue(await self.handle("例子"))
        await self.drain()
        calls = self.plugin.ctx.api.call.await_args_list
        self.assertEqual(calls[0].args, (API + "message.get_msg",))
        self.assertEqual(calls[0].kwargs, {"message_id": "-60002"})
        self.assertEqual(calls[1].args, (API + "group.send_group_msg",))
        self.assertEqual(
            calls[1].kwargs["params"]["message"],
            [
                raw[0],
                {"type": "face", "data": {"id": "178"}},
                {"type": "image", "data": {"file": "base64://aW1hZ2U="}},
                {"type": "video", "data": {"file": "base64://dmlkZW8="}},
            ],
        )

    async def test_foreign_message_keeps_the_original_literal_text(self):
        self.plugin.ctx.api.call.return_value = {
            "group_id": 90004,
            "user_id": 90002,
            "message": [
                {"type": "video", "data": {"url": "https://example.invalid/video"}}
            ],
        }
        with patch("yunzai.chat_tools.download_qq_file") as read:
            parts = await phrase_parts(
                self.plugin,
                self.target,
                [{"type": "text", "data": "[视频]"}],
                "60002",
            )
        self.assertEqual(parts, [{"type": "text", "data": {"text": "[视频]"}}])
        read.assert_not_called()

    async def test_finish_waits_for_inflight_media_capture(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def get_message(*_args, **_kwargs):
            started.set()
            await release.wait()
            return {
                "group_id": 90003,
                "user_id": 90002,
                "message": [{"type": "face", "data": {"id": 178}}],
            }

        self.plugin.ctx.api.call.side_effect = get_message
        await self.handle("#添加例子")
        append = asyncio.create_task(
            self.handle("[表情]", [{"type": "text", "data": "[表情]"}], "60002")
        )
        await asyncio.wait_for(started.wait(), 1)
        finish = asyncio.create_task(self.handle("#结束添加"))
        await asyncio.sleep(0)
        self.assertFalse(finish.done())
        release.set()
        self.assertEqual(await asyncio.gather(append, finish), [True, True])
        await self.drain()
        self.plugin.deliver.assert_awaited_with(self.target, "添加成功：例子")

    async def test_inline_video_custom_face_and_bad_bytes(self):
        self.assertEqual(
            await phrase_parts(
                self.plugin,
                self.target,
                [
                    {"type": "face", "data": 0},
                    {"type": "video", "binary_data_base64": "dmlkZW8="},
                    {"type": "mface", "data": {"file": "base64://aW1hZ2U="}},
                ],
                "",
            ),
            [
                {"type": "face", "data": {"id": "0"}},
                {"type": "video", "data": {"file": "base64://dmlkZW8="}},
                {"type": "image", "data": {"file": "base64://aW1hZ2U="}},
            ],
        )
        with self.assertRaisesRegex(ValueError, "词条视频读取失败"):
            await phrase_parts(
                self.plugin,
                self.target,
                [{"type": "video", "binary_data_base64": "$"}],
                "",
            )
