"""Replay sanitized character materials through the two original source chains."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from yunzai import strategy
from yunzai.store import Store
from yunzai.transport import Target


def post(name: str, tag: str) -> dict:
    """Create distinct URLs for every field and image slot."""
    url = f"https://img.miyoushe.com/{tag}"
    return {
        "post": {
            "subject": f"角色材料 {name}",
            "images": [f"{url}-post-{i}.jpg" for i in range(3)],
        },
        "image_list": [{"url": f"{url}-list-{i}.jpg"} for i in range(3)],
    }


def png(color: str) -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (2, 2), color).save(stream, format="PNG")
    return stream.getvalue()


class MaterialGuideTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.image = png("green")
        self.target = Target("qq", "bot", "player", "", "test", "")

    def store(self, tag: str = "test") -> Store:
        directory = self.base / tag
        directory.mkdir(exist_ok=True)
        return Store(directory / "data.sqlite")

    async def test_large_primary_collection_reaches_image_download(self):
        rows = [post("卡芙卡", "primary")]
        packet = json.dumps({"retcode": 0, "data": {"posts": rows}}).encode()

        def large_collection(url, limit):
            self.assertIn("collection_id=1998643", url)
            self.assertNotIn("response_limit", url)
            if limit < 8_708_673:
                raise ValueError("公告资源超出大小限制")
            return packet

        with (
            patch("yunzai.news.read_public", side_effect=large_collection),
            patch.object(strategy, "read_public", return_value=self.image) as image,
        ):
            self.assertEqual(
                await strategy.material(self.store(), self.target, "sr", "卡芙卡素材"),
                self.image,
            )
            self.assertIn("primary-post-2.jpg?", image.call_args.args[0])

    async def test_source_order_cache_and_refresh(self):
        store = self.store()
        primary, other, last = strategy.MATERIAL_COLLECTIONS["gs"]
        with (
            patch.object(
                strategy, "api", side_effect=[{}, {"posts": [post("刻晴", "other")]}]
            ) as api,
            patch.object(strategy, "read_public", return_value=self.image) as read,
        ):
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "刻晴突破"),
                self.image,
            )
            self.assertEqual(
                [call.kwargs["collection_id"] for call in api.call_args_list],
                [primary, other],
            )
            self.assertIn("other-list-0.jpg?", read.call_args.args[0])

        with (
            patch.object(strategy, "api", return_value={}) as api,
            patch.object(strategy, "read_public") as read,
        ):
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "刻晴材料"),
                self.image,
            )
            self.assertEqual(api.call_args.kwargs["collection_id"], primary)
            read.assert_not_called()

        refreshed = png("red")
        with (
            patch.object(
                strategy, "api", return_value={"posts": [post("刻晴", "primary")]}
            ) as api,
            patch.object(strategy, "read_public", return_value=refreshed) as read,
        ):
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "更新刻晴素材"),
                refreshed,
            )
            self.assertEqual(api.call_args.kwargs["collection_id"], primary)
            self.assertIn("primary-list-1.jpg?", read.call_args.args[0])
            api.reset_mock()
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "刻晴培养"), refreshed
            )
            api.assert_not_called()

        with patch.object(strategy, "api", side_effect=OSError("fixture")) as api:
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "更新刻晴素材"),
                refreshed,
            )
            self.assertEqual(
                [call.kwargs["collection_id"] for call in api.call_args_list],
                [primary, other, last],
            )

    async def test_no_results_unavailable_collection_and_legacy_cache(self):
        store = self.store()
        with patch.object(strategy, "api", return_value={"posts": []}):
            self.assertIsNone(
                await strategy.material(store, self.target, "gs", "刻晴材料")
            )
        with patch.object(strategy, "api", side_effect=ValueError("fixture")):
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "刻晴材料"),
                "暂无素材数据，请稍后再试",
            )
        legacy = store.path.parent / "material-guides" / "gs" / "10000042.jpg"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(self.image)
        with patch.object(strategy, "api") as api:
            self.assertEqual(
                await strategy.material(store, self.target, "gs", "刻晴材料"),
                self.image,
            )
            api.assert_not_called()

    async def test_incomplete_matching_post_and_bad_download_move_to_next_source(self):
        store = self.store()
        bad_slot = post("符玄", "short")
        bad_slot["post"]["images"] = []
        responses = [
            {"posts": [bad_slot, post("符玄", "later-post")]},
            {"posts": [post("符玄", "bad-download")]},
            {"posts": [post("符玄", "last")]},
        ]
        with (
            patch.object(strategy, "api", side_effect=responses),
            patch.object(
                strategy, "read_public", side_effect=[b"invalid", self.image]
            ) as read,
        ):
            self.assertEqual(
                await strategy.material(store, self.target, "sr", "符玄素材"),
                self.image,
            )
            self.assertEqual(
                [
                    call.args[0].split("?")[0].rsplit("/", 1)[1]
                    for call in read.call_args_list
                ],
                ["bad-download-post-0.jpg", "last-list-0.jpg"],
            )

    async def test_role_resolution_and_traveler_notice(self):
        store = self.store()
        store.alias("account:" + self.target.account, "sr", "我的小符", "符玄")
        self.assertEqual(
            strategy.material_role(store, self.target, "sr", "更新我的小符突破"),
            ("sr", "1208"),
        )
        self.assertIsNone(
            strategy.material_role(store, self.target, "gs", "我的小符材料")
        )
        self.assertIsNone(strategy.material_role(store, self.target, "gs", "聊聊材料"))
        with patch.object(strategy, "api") as api:
            for game, command in (("gs", "风主材料"), ("sr", "存护主材料")):
                self.assertEqual(
                    await strategy.material(store, self.target, game, command),
                    "暂无主角素材",
                )
            api.assert_not_called()

    @unittest.skipUnless(
        os.environ.get("GENSHIN_REFERENCE") and shutil.which("node"),
        "Set GENSHIN_REFERENCE to the fixed genshin source",
    )
    async def test_all_image_slots_against_original_handler(self):
        cases = []
        for game, name, command in (
            ("gs", "刻晴", "刻晴突破"),
            ("gs", "珊瑚宫心海", "心海材料"),
            ("sr", "符玄", "符玄素材"),
        ):
            for position, collection in enumerate(strategy.MATERIAL_COLLECTIONS[game]):
                cases.append(
                    {
                        "game": game,
                        "name": name,
                        "cmd": command,
                        "responses": {collection: [post(name, str(position))]},
                    },
                )

        script = r"""
const fs = require('node:fs')
const path = require('node:path')
const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const source = fs.readFileSync(path.join(input.root, 'apps/material.js'), 'utf8')
  .replace(/^import .+$/gm, '').replace('export class material', 'class material')
const results = []
;(async () => {
  for (const fixture of input.cases) {
    const urls = [], requests = []
    const fetch = async url => {
      const id = Number(new URL(url).searchParams.get('collection_id'))
      requests.push(id)
      return {ok:true, json:async () => ({retcode:0, data:{posts:fixture.responses[id] || []}})}
    }
    const Ctor = new Function('plugin','gsCfg','common','fs','fetch','logger','segment',
      source + '\nreturn material')(
        class {}, {getRole: () => ({roleId:42, name:fixture.name})},
        {downFile: async url => { urls.push(url); return true }},
        {existsSync: () => false}, fetch, {mark() {}}, {image: value => value}
      )
    const app = new Ctor()
    app.e = {msg:(fixture.game === 'sr' ? '#星铁' : '#') + fixture.cmd, reply() {}}
    await app.material()
    results.push({urls, requests})
  }
  console.log(JSON.stringify(results))
})().catch(error => { console.error(error); process.exitCode = 1 })
"""
        result = subprocess.run(
            ["node", "-e", script],
            input=json.dumps({"root": os.environ["GENSHIN_REFERENCE"], "cases": cases}),
            encoding="utf-8",
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for index, (case, expected) in enumerate(
            zip(cases, json.loads(result.stdout), strict=True)
        ):
            store = self.store(str(index))

            def collection(_endpoint, *, collection_id, **_params):
                return {"posts": case["responses"].get(collection_id, [])}

            with (
                self.subTest(game=case["game"], command=case["cmd"], index=index),
                patch.object(strategy, "api", side_effect=collection) as api,
                patch.object(strategy, "read_public", return_value=self.image) as read,
            ):
                self.assertEqual(
                    await strategy.material(
                        store, self.target, case["game"], case["cmd"]
                    ),
                    self.image,
                )
                self.assertEqual(
                    [call.kwargs["collection_id"] for call in api.call_args_list],
                    expected["requests"],
                )
                self.assertEqual(
                    [call.args[0] for call in read.call_args_list], expected["urls"]
                )
