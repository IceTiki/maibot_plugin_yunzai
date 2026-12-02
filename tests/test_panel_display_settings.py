"""Offline panel illustration and unreleased-character checks."""

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from PIL import Image, ImageChops
from plugin import create_plugin
from maibot_yunzai_services.media import MiaoView
from maibot_yunzai_services.transport import Target


class PanelDisplaySettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        context = PluginContext("tiki.yunzai", paths=PluginPaths(root, root))
        context.api.call = AsyncMock(return_value={"retcode": 0, "data": {"message_id": 41}})
        self.plugin._set_context(context)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.target = Target("qq", "12345", "67890", "99999", "group", "")

    async def test_all_gacha_pages_keep_display_settings(self):
        self.plugin.admin.overrides.update(render_scale=65, q_face=False, comma_group=4)
        self.plugin.ctx.send.image = AsyncMock(return_value={})
        for mode in ("gachaDetail", "gachaStat"):
            for count in (1, 2):
                with self.subTest(mode=mode, count=count):
                    pages = [
                        {
                            "game": "gs",
                            "uid": "100000001",
                            "poolName": "合成池",
                            "pageInfo": {"page": i + 1, "count": count},
                        }
                        for i in range(count)
                    ]
                    with (
                        patch.object(
                            self.plugin.game, "calc", new=AsyncMock(return_value=pages)
                        ),
                        patch("plugin.render_miao", return_value=b"fixture") as render,
                    ):
                        await self.plugin.deliver(self.target, MiaoView(mode, {"all": True}))
                    views = [call.args[0].values for call in render.call_args_list]
                    self.assertEqual([view["viewData"] for view in views], pages)
                    for view in views:
                        self.assertEqual(
                            (view["renderScale"], view["qFace"], view["commaGroup"]),
                            (65, False, 4),
                        )

    async def test_setting_renders_official_art_when_custom_art_is_disabled(self):
        plugin = self.plugin
        target = self.target
        avatar = json.loads((Path(__file__).with_name("fixtures") / "keqing.json").read_bytes())
        art = BytesIO()
        Image.new("RGB", (80, 100), "#1aa182").save(art, format="PNG")
        gallery = plugin.cards.gallery
        gallery.store_images(target, "gs", str(avatar["id"]), "profile", [art.getvalue()])

        def panel():
            return MiaoView("profile", {"game": "gs", "uid": "123456789", "avatar": avatar})

        first = panel()
        with patch.object(gallery, "panel_sources", return_value=[]):
            await plugin.deliver(target, first, "101")
        self.assertTrue(plugin.cards.original_asset(target, ["101"]).startswith("panel:user-gallery/"))

        plugin.admin.command(plugin.config, "喵喵设置面板图关闭", True)
        second = panel()
        await plugin.deliver(target, second, "102")
        asset = plugin.cards.original_asset(target, ["102"])
        self.assertTrue(asset.startswith("panel:meta-gs/"))
        self.assertIn("刻晴", asset)
        self.assertTrue(second.values["originalArt"])
        self.assertEqual(gallery.read(target.account, first.values["originalArt"]), art.getvalue())

    async def test_settings_change_avatar_asset_and_growth_number_format(self):
        from maibot_yunzai_services.media import render_miao

        plugin = self.plugin
        admin = plugin.admin
        defaults = admin.command(plugin.config, "喵喵设置", True).values["cfg"]
        self.assertEqual(
            (defaults["pro_share_profile_img"], defaults["q_face"], defaults["comma_group"]),
            (False, True, 3),
        )
        def art():
            return MiaoView("talent", {"game": "gs", "id": 10000052})

        images = []

        def capture(view):
            image = render_miao(view)
            images.append(Image.open(BytesIO(image)).convert("RGB"))
            return image

        with (
            patch.object(plugin.ctx.send, "image", new=AsyncMock(return_value=True)),
            patch("plugin.render_miao", side_effect=capture),
        ):
            await plugin.deliver(self.target, art())
            admin.command(plugin.config, "喵喵设置卡通头像关闭", True)
            await plugin.deliver(self.target, art())
        self.assertEqual(images[0].size, images[1].size)
        self.assertIsNotNone(ImageChops.difference(*images).getbbox())

        for setting, expected in (("4", "59,2718"), ("0", "592,718"), ("2", "59,27,18")):
            admin.command(plugin.config, f"喵喵设置逗号{setting}", True)
            result = await plugin.game.calc("grow", text="#养成计算 雾切 50-80+", avatars={})
            self.assertEqual(result["moraTotal"], expected)
            inventory = await plugin.game.calc(
                "growInventory", consume=[{"name": "摩拉", "lack_num": 592718}]
            )
            self.assertEqual(inventory["mora"], expected)

    async def test_share_setting_passes_base_upload_only_when_pro_has_none(self):
        plugin = self.plugin
        gallery = plugin.cards.gallery

        def panel():
            return MiaoView(
                "profile", {"game": "sr", "uid": "123456789", "avatar": {"id": 2306}}
            )

        def sample(account, game, role):
            self.assertEqual((account, game), (self.target.account, "sr"))
            return ("user-gallery/base.png", 1, b"fixture") if role == "1306" else None

        with (
            patch.object(gallery, "panel_sample", side_effect=sample) as choose,
            patch.object(plugin.ctx.send, "image", new=AsyncMock(return_value=True)),
            patch("plugin.render_miao", return_value=b"fixture"),
        ):
            default = panel()
            await plugin.deliver(self.target, default)
            self.assertNotIn("galleryAsset", default.values)
            plugin.admin.command(plugin.config, "喵喵设置共用面板图开启", True)
            shared = panel()
            await plugin.deliver(self.target, shared)
        self.assertEqual([call.args[-1] for call in choose.call_args_list], ["2306", "2306", "1306"])
        self.assertTrue(shared.values["galleryFallback"])
        self.assertEqual(shared.values["galleryAsset"], "user-gallery/base.png")

    async def test_unreleased_panel_stops_before_fetching_a_public_showcase(self):
        game = self.plugin.game
        game.calc = AsyncMock(return_value={"id": 123, "name": "合成未来角色", "game": "gs", "isRelease": False})
        game.refresh_showcase = AsyncMock()
        target = self.target
        self.assertEqual(
            await game.profile(target, "gs", "合成未来角色面板 123456789", not_released_data=True),
            "角色尚未实装",
        )
        self.assertEqual(
            await game.profile(target, "gs", "合成未来角色面板 100000006"),
            "未实装角色面板已禁用...",
        )
        self.assertEqual(
            await game.profile(
                target, "gs", "合成未来角色面板换6命",
                change_spec={
                    "game": "gs", "char": 123, "uid": "123456789",
                    "isRelease": False, "change": {"cons": 6},
                },
            ),
            "未实装角色面板已禁用...",
        )
        game.refresh_showcase.assert_not_awaited()
