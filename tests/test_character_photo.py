"""Replay the wiki's original-picture commands against local synthetic art."""

import asyncio
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from PIL import Image

from plugin import create_plugin
from yunzai.transport import Target


def picture(color: str) -> bytes:
    data = BytesIO()
    Image.new("RGB", (7, 11), color).save(data, format="PNG")
    return data.getvalue()


class CharacterPhotoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"YUNZAI_MIAO_RESOURCES": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        context = PluginContext("tiki.yunzai", paths=PluginPaths(self.root, self.root))
        context.api.call = AsyncMock(return_value={"retcode": 0})
        self.plugin._set_context(context)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)

    @staticmethod
    def event(command: str, group: str = "") -> dict:
        return {
            "platform": "qq",
            "user_id": "90002",
            "group_id": group,
            "stream_id": "fixture",
            "message": {
                "account_id": "90001",
                "message_id": "90003",
                "raw_message": {"type": "text", "data": command},
            },
        }

    def install(self, relative: str, color: str) -> bytes:
        image = picture(color)
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image)
        return image

    async def replay(self, command: str, group: str = "") -> dict:
        action = await self.plugin.followup(**self.event(command, group))
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        return action

    async def test_aliases_send_original_bytes_without_a_uid(self) -> None:
        gs = self.install("character-img/刻晴/upload/art.png", "red")
        sr = self.install("miao-res-plus/character-img/海瑟音/art.png", "blue")
        self.plugin.game.store.alias("account:90001", "gs", "测试角色名", "刻晴")
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            for command, expected in (
                ("#阿晴照片", gs),
                ("刻晴写真", gs),
                ("喵喵刻晴图片", gs),
                ("#测试角色名图像", gs),
                ("#星铁海瑟音照片", sr),
            ):
                with self.subTest(command=command):
                    deliver.reset_mock()
                    self.assertEqual(await self.replay(command), {"action": "abort"})
                    deliver.assert_awaited_once()
                    sent_target, payload, source_id = deliver.await_args.args
                    self.assertEqual(
                        sent_target.owner, Target.read(self.event(command)).owner
                    )
                    self.assertEqual((payload, source_id), (expected, "90003"))

    async def test_upload_and_extra_image_settings(self) -> None:
        target = Target.read(self.event(""))
        uploaded = picture("orange")
        self.plugin.cards.gallery.store_images(
            target, "gs", "10000042", "card", [uploaded]
        )
        extra = self.install("character-img/海瑟音/se/art.png", "green")
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            self.assertEqual(await self.replay("刻晴照片"), {"action": "abort"})
            self.assertEqual(deliver.await_args.args[1], uploaded)
            self.assertEqual(await self.replay("星铁海瑟音照片"), {"action": "abort"})
            self.assertEqual(deliver.await_args.args[1], "暂无图片")
            self.plugin.config.char_pic_se = True
            self.assertEqual(await self.replay("星铁海瑟音照片"), {"action": "abort"})
            self.assertEqual(deliver.await_args.args[1], extra)

    async def test_unknown_and_disabled_photos_are_not_claimed(self) -> None:
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            self.assertEqual(
                await self.replay("不存在的测试角色照片"), {"action": "continue"}
            )
            with patch.object(
                self.plugin,
                "group_options",
                return_value={"disable": ["喵喵:角色资料"]},
            ):
                self.assertEqual(
                    await self.replay("刻晴照片", "90004"), {"action": "continue"}
                )
            self.plugin.config.char_pic = False
            self.plugin.config.avatar_card = True
            for command in ("#刻晴照片", "#刻晴写真", "#刻晴图片", "#刻晴图像"):
                self.assertEqual(await self.replay(command), {"action": "continue"})
            deliver.assert_not_awaited()
            self.assertEqual(await self.replay("#刻晴卡片"), {"action": "abort"})
            self.assertEqual(
                deliver.await_args.args[1], "请先使用 #绑定UID数字 绑定游戏账号"
            )
