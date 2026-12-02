"""Check the daily material aliases and game reset without network access."""

import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from yunzai.feature_names import names
from yunzai.game import PROFILE_PATTERN, Game, split_game
from yunzai.store import Store
from yunzai.transport import Target


class TodayMaterialTests(unittest.IsolatedAsyncioTestCase):
    uid = "123456789"
    target = Target("qq", "bot", "player", "", "", "private")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.game = Game(Store(Path(temporary.name) / "game.sqlite3"))

    async def command(self, command: str):
        self.assertRegex(command, re.compile(PROFILE_PATTERN))
        game, text = split_game(command)
        return await self.game.profile(self.target, game, text)

    def save_avatar(self) -> None:
        fixture = Path(__file__).with_name("fixtures") / "keqing.json"
        row = json.loads(fixture.read_bytes())
        self.game.store.save_avatars("gs", self.uid, {str(row["id"]): row})

    async def test_sunday_needs_no_uid_or_roster(self) -> None:
        with patch.object(self.game, "recent_roster", new_callable=AsyncMock) as roster:
            for command in ("#周日材料", "#周7素材", "#我的周日明日材料"):
                with self.subTest(command=command):
                    self.assertEqual(
                        await self.command(command), "今天周日，全部素材都可以刷哦~"
                    )
            roster.assert_not_awaited()

    async def test_binding_prompt_and_explicit_uid(self) -> None:
        self.assertEqual(await self.command("#周一材料"), "请先#绑定uid")
        self.assertEqual(
            await self.command(f"#周一材料 | {self.uid}"),
            f"查询失败，暂未获得#{self.uid}角色数据，请绑定CK或 #更新面板",
        )
        self.save_avatar()
        view = await self.command(f"#周4素材 | {self.uid}")
        self.assertEqual(view.mode, "today")
        self.assertEqual(view.values["week"], 3)
        self.assertEqual(view.values["uid"], self.uid)
        self.assertEqual(self.game.store.bindings(self.target.owner, "gs"), [])

    async def test_reset_and_wiki_aliases_preserve_talent_statistics(self) -> None:
        self.save_avatar()
        self.game.store.bind(self.target.owner, "gs", self.uid)
        with patch("yunzai.game.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat("2026-11-22T03:59+08:00")
            for command in ("#材料", "#素材", "#我的今日材料", "#每日天赋"):
                with self.subTest(command=command):
                    view = await self.command(command)
                    self.assertEqual((view.mode, view.values["week"]), ("today", 5))
                    self.assertEqual(names("profile", command[1:]), {"喵喵:角色资料"})
            self.assertEqual(
                await self.command("#明天素材"), "今天周日，全部素材都可以刷哦~"
            )
            clock.now.return_value = datetime.fromisoformat("2026-11-22T04:00+08:00")
            self.assertEqual(
                await self.command("#今天素材"), "今天周日，全部素材都可以刷哦~"
            )
            view = await self.command("#明日材料")
            self.assertEqual((view.mode, view.values["week"]), ("today", 0))
            view = await self.command("#周日天赋")
            self.assertEqual((view.mode, view.values["talentDay"]), ("talentStats", 7))
