"""Compare role alias and canonical commands through the fixed Node rules."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from yunzai.media import calculate


FIXTURES = Path(__file__).with_name("fixtures")
BASE_UID = "600000001"
DONOR_UID = "600000002"


class ChangeAliasTests(unittest.TestCase):
    def test_lookup_applies_aliases_per_game(self):
        aliases = {"gs": {"demo": "刻晴"}, "sr": {"demo": "海瑟音"}}
        for game, role in (("gs", "刻晴"), ("sr", "海瑟音")):
            with self.subTest(game=game):
                self.assertEqual(
                    calculate("lookup", game=game, name="DEMO", aliases=aliases),
                    calculate("lookup", game=game, name=role),
                )
                self.assertIsNone(calculate("lookup", game=game, name="DEMO"))

    def test_growth_keeps_original_character_and_weapon_argument_parsing(self):
        aliases = {"gs": {"demo": "刻晴"}, "sr": {"demo": "海瑟音", "雾切": "海瑟音"}}
        actual = calculate("grow", text="#养成计算 demo 等级80+ 天赋1 4 1", aliases=aliases)
        expected = calculate("grow", text="#养成计算 刻晴 等级80+ 天赋1 4 1")
        self.assertEqual(actual, expected)
        self.assertEqual(actual["itemId"], 10000042)
        weapon = calculate("grow", text="#养成计算 雾切 50-80+", aliases=aliases)
        self.assertEqual(weapon, calculate("grow", text="#养成计算 雾切 50-80+"))
        self.assertTrue(weapon["isWeapon"])

    def compare(self, game, fixture, short, canonical, aliases, donor_id=None):
        base = json.loads((FIXTURES / fixture).read_bytes())
        donor = deepcopy(base)
        donor["id"] = donor_id or base["id"]
        donor["artis"]["1"]["level"] = 7
        snapshots = {BASE_UID: {str(base["id"]): base}, DONOR_UID: {str(donor["id"]): donor}}
        expected = calculate("parseChange", text=canonical)
        actual = calculate("parseChange", text=short, aliases=aliases)
        self.assertEqual(actual, expected)
        canonical_panel = calculate("change", game=game, uid=BASE_UID, spec=expected, snapshots=snapshots)
        alias_panel = calculate("change", game=game, uid=BASE_UID, text=short, aliases=aliases, snapshots=snapshots)
        for panel in (alias_panel, canonical_panel):
            for timestamp in ("_time", "_update", "_talent"):
                panel.pop(timestamp, None)
        self.assertEqual(alias_panel, canonical_panel)
        self.assertEqual(alias_panel["artis"]["1"]["level"], 7)
        return alias_panel

    def test_genshin_roles_weapon_and_set_positions(self):
        aliases = {"gs": {"demo": "刻晴", "雪": "神里绫华", "西风剑": "刻晴", "如雷": "刻晴"}}
        common = f"换{DONOR_UID}{{base}}花换如雷换西风剑换{{new}}换{{new}}专武"
        panel = self.compare(
            "gs", "keqing.json",
            "#DEMO面板" + common.format(base="demo", new="雪"),
            "#刻晴面板" + common.format(base="刻晴", new="神里绫华"),
            aliases,
        )
        self.assertEqual(panel["id"], 10000002)
        self.assertEqual(panel["weapon"]["name"], "雾切之回光")
        weapon = calculate("parseChange", text="#demo面板换西风剑", aliases=aliases)
        self.assertEqual(weapon["change"]["weapon"]["weapon"], "西风剑")

    def test_starrail_same_alias_prefers_requested_game(self):
        aliases = {"gs": {"demo": "刻晴"}, "sr": {"demo": "海瑟音", "蝶": "卡芙卡"}}
        panel = self.compare(
            "sr", "hysilens.json",
            f"#星铁demo遗器换{DONOR_UID}蝶头换蝶换蝶专武",
            f"#星铁海瑟音遗器换{DONOR_UID}卡芙卡头换卡芙卡换卡芙卡专武",
            aliases, donor_id=1005,
        )
        self.assertEqual(panel["id"], 1005)
        self.assertEqual(str(panel["weapon"]["id"]), "23006")  # 只需等待
        self.assertEqual(calculate("parseChange", text="#demo面板换六命", aliases=aliases)["char"], 10000042)
        self.assertFalse(calculate("parseChange", text="#demo面板换六命"))

    def test_configured_alias_can_shadow_a_name_but_cannot_shadow_an_id(self):
        aliases = {"gs": {"刻晴": "神里绫华", "10000042": "神里绫华"}}
        self.assertEqual(calculate("parseChange", text="#刻晴换六命", aliases=aliases)["char"], 10000002)
        self.assertEqual(calculate("parseChange", text="#10000042换六命", aliases=aliases)["char"], 10000042)

    def test_traveler_element_precedes_a_configured_alias(self):
        for name in ("雷旅行者", "荧火", "electro主角"):
            with self.subTest(name=name):
                self.assertEqual(
                    calculate("lookup", game="gs", name=name, aliases={"gs": {name: "刻晴"}}),
                    calculate("lookup", game="gs", name=name),
                )
