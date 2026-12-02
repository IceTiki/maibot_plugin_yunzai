from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from yunzai.game import PROFILE_PATTERN, Game, split_game
from yunzai.media import MiaoView, calculate
from yunzai.store import Store
from yunzai.transport import Target


class OfflineGame(Game):
    async def calc(self, operation: str, **kwargs: Any) -> Any:
        return calculate(operation, **kwargs)


class ProfileDamageViewTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "profile.sqlite3")
        self.target = Target("qq", "bot", "12345", "", "", "")
        self.game = OfflineGame(store)
        for game, name, uid in (
            ("gs", "keqing", "100000001"),
            ("sr", "hysilens", "100000002"),
        ):
            fixture = Path(__file__).parent / "fixtures" / f"{name}.json"
            avatar = json.loads(fixture.read_bytes())
            store.bind(self.target.owner, game, uid)
            store.save_avatars(game, uid, {str(avatar["id"]): avatar})

    def profile(self, text: str) -> MiaoView:
        self.assertRegex(text, PROFILE_PATTERN)
        game, cmd = split_game(text)
        with self.assertRaises(StopIteration) as done:
            self.game.profile(self.target, game, cmd, group_rank=False).send(None)
        view = done.exception.value
        self.assertIsInstance(view, MiaoView)
        return view

    def test_weapon_uses_same_damage_mode_and_default_as_plain_damage(self) -> None:
        for character in ("#刻晴", "*海瑟音"):
            with self.subTest(character=character):
                weapon = self.profile(character + "武器")
                damage = self.profile(character + "伤害")
                self.assertEqual(weapon.mode, "dmg")
                self.assertEqual(weapon, damage)
                self.assertIsNone(damage.values["index"])

    def test_explicit_zero_is_distinct_from_the_default(self) -> None:
        self.assertEqual(self.profile("#刻晴伤害0").values["index"], 0)
        self.assertEqual(self.profile("#刻晴伤害01").values["index"], 1)
        self.assertEqual(self.profile("#刻晴武器2").values["index"], 2)

    def test_out_of_range_describes_the_number_of_available_damage_rows(self) -> None:
        for text in ("#刻晴武器5", "#刻晴伤害99"):
            self.assertTrue(re.fullmatch(PROFILE_PATTERN, text))
            game, cmd = split_game(text)
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "刻晴最多只支持4种伤害计算"):
                    self.game.profile(self.target, game, cmd, group_rank=False).send(
                        None
                    )
