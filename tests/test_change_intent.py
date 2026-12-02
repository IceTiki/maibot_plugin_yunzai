"""Prove the local fast path accepts only a subset of the fixed Node parser."""

import shutil
import unittest

from yunzai.change_intent import quick_change_intent
from yunzai.media import ROOT, calculate


FAST_CASES = (
    ("gs", "刻晴面板换0命"),
    ("gs", "UID:100000001阿晴伤害12换 六命"),
    ("gs", "KeQing详情UID：1800000001换满命"),
    ("gs", "旅行者面版 换零命"),
    ("sr", "毁灭开拓者遗器换0魂"),
    ("sr", "海瑟音换二星魂"),
    ("gs", "海瑟音面板换满行迹"),
    ("gs", "刻晴圣遗物换天赋10,10,9"),
    ("sr", "UID 800000001海瑟音面板换天赋6 9 9 10"),
    ("gs", "刻晴面板换满精武器"),
    ("sr", "海瑟音面板换叠影4武器"),
)
FALLBACK_CASES = (
    ("gs", "刻晴面板换西风剑"),
    ("gs", "刻晴面板换如雷套4"),
    ("gs", "刻晴面板换胡桃花+羽毛"),
    ("gs", "刻晴面板换今天吃什么换0命"),
    ("gs", "刻晴面板换拟个满命玩笑"),
    ("gs", "旅行者面板换风元素"),
    ("gs", "风旅行者面板换0命"),
)
INVALID_CASES = (
    ("gs", "今天想换菜单"),
    ("gs", "刻晴面板换今天吃什么"),
    ("gs", "刻晴面板换不存在的角色专武"),
    ("gs", "刻晴面板换武器"),
    ("gs", "刻晴说换0命"),
    ("gs", "刻晴面板换7命"),
    ("gs", "刻晴面板换满行迹"),
    ("gs", "刻晴面板换等级90"),
    ("gs", "刻晴面板换0命\n多了一行"),
    ("gs", "刻晴面板换精炼满武器"),
    ("zzz", "刻晴面板换0命"),
)


class ChangeIntentTests(unittest.TestCase):
    def test_custom_aliases_preserve_game_preference_and_unknown_fallback(self):
        aliases = {
            "gs": {"海瑟音": "刻晴", "阿晴": "未收录角色"},
            "sr": {"阿晴": "海瑟音", "风旅行者": "海瑟音"},
        }
        self.assertTrue(quick_change_intent("gs", "海瑟音面板换天赋10,10,10", aliases))
        self.assertFalse(quick_change_intent("gs", "海瑟音面板换满行迹", aliases))
        self.assertTrue(quick_change_intent("sr", "海瑟音面板换满行迹", aliases))
        self.assertTrue(quick_change_intent("sr", "阿晴面板换满行迹", aliases))
        self.assertFalse(quick_change_intent("gs", "阿晴面板换0命", aliases))
        self.assertFalse(quick_change_intent("gs", "风旅行者面板换满行迹", aliases))

    def test_local_subset(self) -> None:
        for game, command in FAST_CASES:
            with self.subTest(game=game, command=command):
                self.assertTrue(quick_change_intent(game, command))
        for game, command in (*FALLBACK_CASES, *INVALID_CASES):
            with self.subTest(game=game, command=command):
                self.assertFalse(quick_change_intent(game, command))

    @unittest.skipUnless(
        shutil.which("node") and (ROOT / "engine/runtime/REVISION").exists(),
        "The fixed JavaScript runtime is required for parser comparison",
    )
    def test_matches_are_accepted_by_fixed_parser_and_other_inputs_fall_back(self):
        for cases, expected in (
            (FAST_CASES, True),
            (FALLBACK_CASES, True),
            (INVALID_CASES, False),
        ):
            for game, command in cases:
                if game == "zzz":
                    # The game is rejected by the Host before invoking the renderer.
                    continue
                with self.subTest(game=game, command=command):
                    prefix = "#星铁" if game == "sr" else "#"
                    spec = calculate("parseChange", text=prefix + command)
                    self.assertEqual(bool(spec and spec.get("change")), expected)
