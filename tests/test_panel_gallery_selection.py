"""Validate pinned panel art tiers with synthetic assets and uploads."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from yunzai.character_card import CharacterCards
from yunzai.gallery import Gallery
from yunzai.store import Store
from yunzai.transport import Target


ROOT = Path(__file__).resolve().parents[1]


def picture(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 20), color).save(buffer, "PNG")
    return buffer.getvalue()


class PanelGallerySelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.gallery = Gallery(Store(self.root / "game.sqlite3"))
        self.target = Target("qq", "account", "owner", "", "", "")

    def install(self, relative: str, color: str = "red") -> bytes:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = picture(color)
        path.write_bytes(raw)
        return raw

    def choose(self, draws: list[dict]) -> list[str]:
        script = """
import fs from 'node:fs'
import {profileArt} from './engine/panel-gallery.mjs'
const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const root = process.env.YUNZAI_MIAO_RESOURCES
const result = input.map(({draw, game = 'gs', extra = {}, options = {}}) => {
  const char = {...extra.char, checkCostume: () => false}
  const profile = {game, id: 10000042, name: '刻晴', ...extra, char}
  return decodeURIComponent(profileArt(profile, root, options, () => draw) || '')
})
console.log(JSON.stringify(result))
"""
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            input=json.dumps(draws, ensure_ascii=False).encode(),
            cwd=ROOT,
            env={**os.environ, "YUNZAI_MIAO_RESOURCES": str(self.root)},
            capture_output=True,
            check=True,
            timeout=15,
        )
        return json.loads(result.stdout)

    def test_pro_fallback_does_not_replace_a_dedicated_image(self):
        base = "profile/normal-character/花火.png"
        pro = "profile/normal-character/花火Pro.png"
        special = "profile/super-character/花火.png"
        upload = "user-gallery/fixture.png"
        self.install(base)

        def draw(**options):
            return {"game": "sr", "draw": 0, "extra": {"name": "花火Pro"},
                    "options": options}

        self.assertEqual(self.choose([draw(), draw(proShareProfileImg=True)]), ["", base])
        self.install(pro)
        self.assertEqual(self.choose([draw(
            proShareProfileImg=True, galleryAsset=upload, galleryCount=1,
            galleryFallback=True,
        )]), [pro])
        self.install(special)
        enhanced = draw(proShareProfileImg=True)
        enhanced["extra"]["cons"] = 6
        self.assertEqual(self.choose([enhanced]), [special])

    def test_uploads_and_both_read_only_sources_get_equal_weight_per_image(self):
        first = "profile/normal-character/刻晴.png"
        second = "other/刻晴/带空格 (图).png"
        self.install(first)
        self.install(second)
        input = {
            "galleryAsset": "user-gallery/sample.png",
            "galleryCount": 2,
            "panelGallerySources": ["profile", "other"],
        }
        result = self.choose([{"draw": draw, "options": input} for draw in (0.1, 0.3, 0.6, 0.9)])
        self.assertEqual(result, [first, second, input["galleryAsset"], input["galleryAsset"]])

    def test_super_tier_rules_and_fallback_reuse_pinned_miao(self):
        normal = "profile/normal-character/刻晴.png"
        special = "profile/super-character/刻晴/special.png"
        official = "meta-gs/character/刻晴/imgs/splash0.webp"
        self.install(normal)
        self.install(special)
        self.install(official)
        options = {"galleryAsset": "user-gallery/sample.png", "galleryCount": 3}
        for qualifying in (
            {"cons": 6},
            {"artis": {"markClass": "ACE"}},
            {"artis": {"markClass": "MAX"}},
            {"talent": [{"original": 10}] * 3},
        ):
            with self.subTest(qualifying=qualifying):
                draws = [
                    {"draw": 0.0, "options": options},
                    {"draw": 0.999, "options": options, "extra": qualifying},
                ]
                self.assertEqual(self.choose(draws), [normal, special])
        (self.root / special).unlink()
        self.assertEqual(
            self.choose(
                [
                    {"draw": 0.999, "options": options, "extra": {"cons": 6}},
                    {"draw": 0.0, "extra": {"cons": 6}},
                ]
            ),
            [options["galleryAsset"], normal],
        )
        (self.root / normal).unlink()
        self.assertEqual(self.choose([{"draw": 0.0, "extra": {"cons": 6}}]), [official])

    def test_starrail_trace_gate_uses_the_shared_trailblazer_name(self):
        default = "profile/normal-character/穹.png"
        special = "profile/super-character/穹.png"
        self.install(default)
        self.install(special)
        tree_ids = [101, 102, 103, *range(201, 211), 301, 302]
        profile = {
            "id": 8001,
            "name": "穹·毁灭",
            "char": {"isTrailblazer": True},
            "talent": [{"original": level} for level in (6, 10, 10, 10)],
            "trees": [{"pointId": ident} for ident in tree_ids],
        }
        # The plain fixture supplies a callable costume check in the JS worker.
        incomplete = {**profile, "trees": [{"pointId": 999}]}
        result = self.choose(
            [{"draw": 0.0, "game": "sr", "extra": row} for row in (profile, incomplete)]
        )
        self.assertEqual(result, [special, default])

    def test_panel_snapshot_and_delete_keep_installed_assets_read_only(self):
        with patch.dict(
            os.environ,
            {
                "YUNZAI_MIAO_RESOURCES": str(self.root),
                "YUNZAI_PANEL_GALLERY_SOURCES": os.pathsep.join(("profile", "other", "..")),
            },
        ):
            installed = "other/normal-character/刻晴.png"
            original = self.install(installed)
            self.assertEqual(self.gallery.panel_sources(), ["profile", "other"])
            self.assertEqual(self.gallery.installed("刻晴"), [installed])
            uploads = [picture("blue"), picture("green")]
            self.gallery.store_images(self.target, "gs", "10000042", "profile", uploads)
            asset, weight, data = self.gallery.panel_sample("account", "gs", "10000042")
            self.assertEqual(weight, 2)
            self.assertIn(data, uploads)
            self.assertEqual(self.gallery.read("account", asset), data)
            self.assertEqual(self.gallery.read("account", installed), original)
            self.assertIsNone(self.gallery.panel_sample("other", "gs", "10000042"))
            self.assertTrue(self.gallery.delete_panel("account", "gs", "10000042", "1"))
            self.assertTrue(self.gallery.delete_panel("account", "gs", "10000042", "1"))
            self.assertFalse(self.gallery.delete_panel("account", "gs", "10000042", "1"))
            self.assertEqual((self.root / installed).read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "已从图库删除"):
                self.gallery.read("account", asset)

    def test_legacy_default_deletes_persist_for_listing_original_and_random_pool(self):
        first = "profile/normal-character/刻晴.webp"
        second = "profile/normal-character/刻晴/01 带空格 (原图).png"
        third = "profile/normal-character/刻晴/02.png"
        flattened = "profile/刻晴.png"
        readonly = "other/normal-character/刻晴.png"
        original = self.install(second, "red")
        for asset in (third, first, flattened, readonly):
            self.install(asset)
        with patch.dict(
            os.environ,
            {
                "YUNZAI_MIAO_RESOURCES": str(self.root),
                "YUNZAI_PANEL_GALLERY_SOURCES": os.pathsep.join(("profile", "other")),
            },
        ):
            self.gallery.store_images(
                self.target, "gs", "10000042", "profile", [picture("green")]
            )
            upload = self.gallery.images("account", "gs", "10000042", "profile")[0][0]
            self.assertEqual(
                self.gallery.panel_listing("account", "gs", "10000042", "刻晴"),
                ([first, second, third, upload], [flattened, readonly]),
            )
            cards = CharacterCards(self.gallery.store)
            cards.remember(self.target, ["90123"], "panel:" + second)
            quote = [{"type": "reply", "data": "90123"}]
            self.assertEqual(cards.original(self.target, quote, True), original)
            self.assertTrue(self.gallery.delete_panel("account", "gs", "10000042", "2"))
            self.assertFalse(
                self.gallery.delete_panel("account", "gs", "10000042", "4")
            )
            reloaded = Gallery(Store(self.root / "game.sqlite3"))
            self.assertEqual(
                reloaded.panel_listing("account", "gs", "10000042", "刻晴"),
                ([first, third, upload], [flattened, readonly]),
            )
            self.assertEqual(
                reloaded.panel_listing("other", "gs", "10000042", "刻晴"),
                ([first, second, third], [flattened, readonly]),
            )
            self.assertEqual((self.root / second).read_bytes(), original)
            self.assertEqual(reloaded.read("other", second), original)
            self.assertIn("忘了原图", cards.original(self.target, quote, True))
            draws = [
                {
                    "draw": draw,
                    "options": {
                        "panelGallerySources": ["profile", "other"],
                        "panelGalleryHidden": reloaded.hidden_panel_images("account"),
                    },
                }
                for draw in (0, 0.25, 0.5, 0.75)
            ]
            self.assertEqual(self.choose(draws), [first, third, flattened, readonly])


class PanelGalleryPermissionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_list_headers_and_manage_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            default = root / "profile/normal-character/刻晴.png"
            custom = root / "other/刻晴.png"
            for asset in (default, custom):
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.write_bytes(picture("red"))
            gallery = Gallery(Store(root / "cache.sqlite3"))
            target = Target("qq", "bot", "member", "group", "", "")
            api_call = AsyncMock(return_value={"role": "member"})
            deliver = AsyncMock()
            opts = {"imgAddLimit": 1}
            plugin = SimpleNamespace(
                group_options=lambda _: opts,
                config=SimpleNamespace(owners=(), image_permission=2),
                ctx=SimpleNamespace(api=SimpleNamespace(call=api_call)),
                deliver=deliver,
                option=lambda _: 3,
            )
            listing = gallery.match_command(target, "刻晴面板图列表")
            delete = gallery.match_command(target, "#删除刻晴面板图1")
            with (
                patch.dict(
                    os.environ,
                    {
                        "YUNZAI_MIAO_RESOURCES": str(root),
                        "YUNZAI_PANEL_GALLERY_SOURCES": "other",
                    },
                ),
                patch("yunzai.gallery.send_forward", new=AsyncMock()) as forward,
            ):
                await gallery.handle(plugin, target, listing, [])
                labels = [
                    node["data"]["content"][0]["data"]["text"]
                    for node in forward.await_args.args[2]
                ]
                self.assertEqual(
                    labels,
                    [
                        "当前查看的是刻晴面板图,共1张，可输入【#删除刻晴面板图(序列号)】进行删除",
                        "1.",
                        "以下1张来自自定义图库，仅展示，无法删除",
                        "自定义图库 1.",
                    ],
                )
                await gallery.handle(plugin, target, delete, [])
                self.assertEqual(deliver.await_args.args[1], "只有管理员才能删除...")
                self.assertEqual(gallery.hidden_panel_images("bot"), [])
                opts["imgAddLimit"] = 0
                await gallery.handle(plugin, target, delete, [])
                self.assertEqual(deliver.await_args.args[1], "删除成功")
                self.assertTrue(default.is_file())
                self.assertTrue(custom.is_file())
                await gallery.handle(plugin, target, delete, [])
                self.assertEqual(
                    deliver.await_args.args[1], "删除失败，请检查序列号是否正确"
                )
