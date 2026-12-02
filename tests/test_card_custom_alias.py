from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from yunzai.character_card import CharacterCards, resolve_for_account
from yunzai.store import Store
from yunzai.transport import Target


class CardCustomAliasTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "game.sqlite")
        self.cards = CharacterCards(self.store)
        self.target = Target("qq", "90001", "12345", "", "direct", "test")

    def test_card_and_picture_find_other_games_custom_names(self) -> None:
        self.store.alias("account:90001", "sr", "海风铃", "海瑟音")
        expected = self.cards.named_card(self.target, "gs", "海瑟音卡片")
        self.assertEqual(expected[1][0], "sr")
        self.assertTrue(self.cards.matches_card(self.target, "gs", "海风铃卡片"))
        self.assertEqual(
            self.cards.named_card(self.target, "gs", "海风铃卡片"), expected
        )
        self.assertEqual(
            self.cards.photo_character(self.target, "海风铃照片"), expected[1]
        )
        self.assertIsNone(resolve_for_account(self.store, "90002", "海风铃", "gs"))
        self.store.bind(self.target.owner, "sr", "123456789")
        with patch.object(
            self.cards.gallery, "choose", return_value={"img": "fixture"}
        ):
            direct = self.cards.command(self.target, "gs", "海瑟音卡片")
            nickname = self.cards.command(self.target, "gs", "海风铃卡片")
        self.assertEqual(direct.mode, "card")
        self.assertEqual(nickname, direct)

    def test_preferred_game_and_manual_overrides_preserve_data_id(self) -> None:
        self.store.alias("account:90001", "gs", "阿晴", "琴")
        self.store.alias("account:90001", "sr", "阿晴", "海瑟音")
        self.store.alias("account:90001", "gs", "10000042", "琴")
        resolve = lambda name, game: resolve_for_account(
            self.store, self.target.account, name, game
        )
        self.assertEqual(resolve("阿晴", "gs"), resolve("琴", "gs"))
        self.assertEqual(resolve("阿晴", "sr"), resolve("海瑟音", "sr"))
        self.assertEqual(resolve("10000042", "gs"), resolve("刻晴", "gs"))

    def test_explicit_traveler_element_precedes_same_name_override(self) -> None:
        self.assertEqual(
            self.cards.named_card(self.target, "gs", "雷旅行者卡片")[1],
            ("gs", "20000000"),
        )
        self.assertIsNone(self.cards.named_card(self.target, "sr", "雷旅行者卡片")[1])
        self.store.alias("account:90001", "gs", "雷旅行者", "琴")
        self.store.alias("account:90001", "gs", "20000000", "琴")
        for name in ("雷旅行者", "20000000", "荧火", "electro主角"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.cards.named_card(self.target, "gs", name + "卡片")[1],
                    ("gs", "20000000"),
                )

    def test_relationship_command_resolves_list_in_one_read(self) -> None:
        self.store.alias("account:90001", "gs", "薄荷灯", "刻晴")
        self.store.alias("account:90001", "gs", "夜风", "琴")
        with patch.object(
            self.store, "character_aliases", wraps=self.store.character_aliases
        ) as aliases:
            direct = self.cards.command(self.target, "gs", "女友设置刻晴,琴")
            nickname = self.cards.command(self.target, "gs", "女友设置薄荷灯,夜风")
        self.assertEqual(aliases.call_count, 2)
        self.assertEqual(nickname, direct)
        self.assertIn("刻晴", str(nickname))
        self.assertIn("琴", str(nickname))
