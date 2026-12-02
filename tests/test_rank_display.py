"""Offline fixtures for fixed group-ranking display modes and ordering."""

import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image

from yunzai.game import Game
from yunzai.media import render_miao
from yunzai.rankings import PRESET_UID, rank_query_kind, rank_query_name
from yunzai.store import Store
from yunzai.transport import Target


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures")


class RankDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / "game.sqlite3")
        self.game = Game(store)
        self.ranks = self.game.community.rankings
        self.target = Target("qq", "bot1", "10", "100", "fixture", "")
        self.gs = json.loads((FIXTURES / "keqing.json").read_bytes())
        self.sr = json.loads((FIXTURES / "hysilens.json").read_bytes())

    async def query(self, game, command, **kwargs):
        target = kwargs.pop("target", self.target)
        return await self.ranks.query(self.game, target, game, command, False, False, **kwargs)

    def save(self, game, uid, avatar):
        self.game.store.save_avatars(game, uid, {str(avatar["id"]): avatar})

    async def test_list_terms_precede_strongest_and_preset(self):
        for command in ("群排名最强刻晴", "排行极限刻晴", "群最多刻晴排行"):
            self.assertEqual(rank_query_kind(command), "list")
            self.assertEqual(rank_query_name(command), "刻晴")
        self.assertIsNone(rank_query_kind("群最多刻晴"))
        self.assertEqual(rank_query_kind("群最强刻晴列表"), "list")
        self.assertEqual(rank_query_name("群最强刻晴列表"), "刻晴列表")
        self.assertIsNone(await self.query("gs", "群最强刻晴列表"))
        self.assertEqual(rank_query_kind("极限刻晴"), "super")
        self.assertIsNone(rank_query_kind("刷新群排行"))
        for uid in ("600000001", "600000002"):
            self.save("gs", uid, self.gs)
            self.ranks.observe(self.target, "gs", uid, [self.gs["id"]])

        board = await self.query("gs", "群排名最强刻晴")
        self.assertEqual(board.mode, "rank")
        self.assertEqual(board.values["title"], "#刻晴排行")
        self.assertEqual([row["uid"] for row in board.values["members"]], ["600000002", "600000001"])
        self.game.store.enemy_level(self.target.owner, 90)
        strongest = await self.query("gs", "群最强刻晴")
        self.assertEqual(strongest.mode, "profile")
        self.assertEqual(strongest.values["uid"], "600000002")
        self.assertEqual(strongest.values["enemyLv"], 90)

        mark = await self.query("gs", "刻晴评分排行")
        self.assertEqual(mark.values["title"], "#刻晴圣遗物评分排行")
        self.assertEqual(mark.values["members"][0]["value"], 209.0)
        overall = await self.query("gs", "群最高分排行")
        self.assertEqual(overall.values["title"], "#最高分排行")
        self.assertEqual([row["uid"] for row in overall.values["members"]], ["600000002"])

    async def test_presets_use_only_the_fixed_uid_without_joining_the_board(self):
        private = replace(self.target, group="")
        with patch.object(self.game, "refresh_showcase", new=AsyncMock()) as network:
            self.save("gs", "600000001", self.gs)
            self.assertIsNone(await self.query("gs", "极限刻晴", target=private))
            incomplete = {"id": self.gs["id"], "level": 1}
            self.save("gs", PRESET_UID, incomplete)
            self.assertIsNone(await self.query("gs", "极限刻晴", target=private))
            self.save("gs", PRESET_UID, self.gs)
            result = await self.query("gs", "极限刻晴", target=private, enabled_globally=False)
            self.assertEqual((result.mode, result.values["uid"]), ("profile", PRESET_UID))

            sr = {**self.sr, "id": 8002}
            self.save("sr", PRESET_UID, sr)
            trailblazer = await self.query("sr", "极限毁灭开拓者", target=private)
            self.assertEqual(trailblazer.values["avatar"]["id"], 8002)
            self.assertEqual(trailblazer.values["enemyLv"], 80)
            network.assert_not_awaited()
        with self.game.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM rank_groups").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM rank_members").fetchone()[0], 0)

    async def test_preset_release_setting_and_starrail_empty_board_text(self):
        self.save("gs", PRESET_UID, self.gs)
        original = self.game.calc

        async def unreleased(action, **kwargs):
            result = await original(action, **kwargs)
            return {**result, "isRelease": False} if action == "lookup" else result

        with patch.object(self.game, "calc", side_effect=unreleased):
            self.assertEqual(await self.query("gs", "极限刻晴"), "未实装角色面板已禁用...")
            self.game.not_released_data = lambda: True
            self.assertEqual((await self.query("gs", "极限刻晴")).mode, "profile")
        self.assertIn("【*面板】", await self.query("sr", "海瑟音评分排行"))

    def test_render_order_short_title_and_optional_public_avatar(self):
        script = """
import fs from 'node:fs'
for (const kind of ['artifact', 'character', 'material', 'weapon']) {
  await import('./engine/runtime/resources/meta-gs/' + kind + '/index.js')
}
const {rankView} = await import('./engine/rank-view.mjs')
const data = JSON.parse(fs.readFileSync(0, 'utf8'))
const score = rankView(data).list
const damage = rankView({...data, metric: 'damage'}).list
const overall = rankView({...data, character: null}).list
process.stdout.write(JSON.stringify({score, damage, overall}), () => process.exit(0))
"""
        sample = {
            "game": "gs",
            "character": {"id": 10000042, "name": "刻晴", "weapon": "sword"},
            "metric": "mark",
            "members": [
                {
                    "avatar": self.gs,
                    "uid": "600000002",
                    "qqFace": "https://avatar.example/fixture.png",
                    "avg": 42,
                    "dmgTitle": "第一轮 · 特别长的样本输出伤害",
                },
                {"avatar": self.gs, "uid": "600000001", "avg": 41, "dmgTitle": "普通"},
            ],
        }
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT,
            input=json.dumps(sample, ensure_ascii=False).encode(),
            capture_output=True,
            check=True,
            timeout=15,
        )
        rendered = json.loads(result.stdout)
        self.assertEqual([row["uid"] for row in rendered["score"]], ["600000001", "600000002"])
        self.assertEqual([row["uid"] for row in rendered["damage"]], ["600000002", "600000001"])
        self.assertEqual([row["uid"] for row in rendered["overall"]], ["600000001", "600000002"])
        first, second = rendered["damage"]
        self.assertEqual(first["dmg"]["title"], "第一轮特别长的样本输出")
        self.assertEqual(first["qqFace"], "https://avatar.example/fixture.png")
        self.assertNotIn("qqFace", second)

    async def test_rank_png_renders_avatar_from_offline_mapping(self) -> None:
        for uid in ("600000001", "600000002"):
            self.save("gs", uid, self.gs)
            self.ranks.observe(self.target, "gs", uid, [self.gs["id"]])
        board = await self.query("gs", "群排名最强刻晴")
        self.assertEqual(board.mode, "rank")
        self.assertEqual(len(board.values["members"]), 2)

        color = (5, 253, 127)
        avatar_url = "https://rank-avatar.invalid/fixture.png"
        with tempfile.TemporaryDirectory() as directory:
            avatar_file = Path(directory) / "fixture.png"
            Image.new("RGB", (120, 120), color).save(avatar_file)
            values = {**board.values, "newsImages": {avatar_url: str(avatar_file)}}
            members = values["members"]
            with_avatar = replace(
                board,
                values={
                    **values,
                    "members": [{**members[0], "qqFace": avatar_url}, *members[1:]],
                },
            )
            without_avatar = replace(board, values=values)

            for view, expects_avatar in ((with_avatar, True), (without_avatar, False)):
                with Image.open(BytesIO(render_miao(view))) as png:
                    self.assertEqual(png.format, "PNG")
                    count = sum(pixel == color for pixel in png.convert("RGB").getdata())
                if expects_avatar:
                    self.assertGreater(count, 300)
                else:
                    self.assertEqual(count, 0)
