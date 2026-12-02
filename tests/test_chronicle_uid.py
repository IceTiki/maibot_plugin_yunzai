"""Replay fixed role commands with explicit public UIDs and synthetic credentials."""

import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import genshin

from yunzai.chronicle import (
    PATTERN,
    chronicle,
    explicit_role_query,
    public_role_command,
)
from yunzai.game import Game
from yunzai.store import Store
from yunzai.transport import Target


class ChronicleUidTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.game = Game(Store(Path(temporary.name) / "game.sqlite"))
        self.target = Target("qq", "90001", "90002", "99999", "testing", "")

    def test_matches_only_the_fixed_command_suffix(self) -> None:
        for text in (
            "#宝箱123456789",
            "#原神上期深渊12层 123456789",
            "#五星武器1812345678",
            "上期深渊12层 123456789",
        ):
            self.assertIsNotNone(re.fullmatch(PATTERN, text))
        self.assertEqual(
            explicit_role_query("上期深渊12层 123456789"), ("上期深渊12层", "123456789")
        )
        for text in (
            "深渊第12层12345678",
            "探索1234567890",
            "角色123456789",
            "武器１２３４５６７８９",
        ):
            self.assertIsNone(explicit_role_query(text))

    async def test_explicit_target_uses_only_opted_in_public_credentials(self) -> None:
        vault = self.game.vault
        stranger = Target("qq", self.target.account, "90003", "", "", "")
        uid = "123456789"
        vault.save(stranger.owner, "gs", uid, "cn", "fixture=stranger")
        self.game.store.bind(self.target.owner, "gs", "123456788")
        with patch.object(genshin, "Client") as factory:
            with self.assertRaisesRegex(ValueError, "尚未绑定"):
                await chronicle(self.game, self.target, "gs", "宝箱" + uid)
        factory.assert_not_called()

        encrypted = vault.cipher().encrypt(b"fixture=shared")
        with self.game.store.connection(True) as db:
            db.execute(
                "INSERT INTO public_query_accounts VALUES(?,?,?)",
                (self.target.account, "123456787", encrypted),
            )
        api = AsyncMock(side_effect=[{"stats": {"active_day_number": 5}}, {}])
        with patch.object(
            genshin,
            "Client",
            return_value=SimpleNamespace(default_game="gs", request_game_record=api),
        ) as factory:
            view = await chronicle(self.game, self.target, "gs", "宝箱 " + uid)
        self.assertEqual(factory.call_args.kwargs["cookies"], "fixture=shared")
        self.assertEqual(api.await_args_list[0].kwargs["params"]["role_id"], int(uid))
        self.assertEqual(
            (view.mode, view.values["uid"], view.values["user"]),
            ("roleExplore", uid, self.target.user),
        )
        self.assertEqual(
            self.game.store.bindings(self.target.owner, "gs"), ["123456788"]
        )

    async def test_floor_and_weapon_keep_template_and_explicit_uid(self) -> None:
        uid = "1812345678"
        weapon = {"weapon": {"rarity": 5}}
        api = AsyncMock(side_effect=[{"stats": {}}, {"list": [weapon]}])
        abyss = AsyncMock(return_value={"floors": [{"index": 12}, {"index": "12", "levels": []}]})
        client = SimpleNamespace(
            default_game="gs", request_game_record=api, get_genshin_spiral_abyss=abyss
        )
        with patch.object(
            self.game.public_queries, "client", return_value=client
        ) as select:
            floor = await chronicle(
                self.game, self.target, "gs", "上期深渊十二层 " + uid
            )
            weapons = await chronicle(self.game, self.target, "gs", "五星武器" + uid)
        self.assertEqual(
            [call.args for call in select.call_args_list], [(self.target, uid)] * 2
        )
        abyss.assert_awaited_once_with(int(uid), previous=True, raw=True)
        self.assertEqual(
            (floor.mode, floor.values["data"]["floorIndex"]), ("abyssFloor", 12)
        )
        self.assertEqual(floor.values["data"]["floor"], {"index": "12", "levels": []})
        self.assertEqual(
            (weapons.mode, weapons.values["data"]["avatars"]), ("weaponList", [weapon])
        )

    async def test_mention_overrides_body_without_moving_credentials_or_binding(
        self,
    ) -> None:
        person = replace(self.target, user="90003")
        self.game.store.bind(person.owner, "gs", "123456789")
        query = SimpleNamespace(
            default_game="gs", request_game_record=AsyncMock(return_value={})
        )
        with patch.object(
            self.game.public_queries, "client", return_value=query
        ) as select:
            await chronicle(
                self.game,
                self.target,
                "gs",
                "探索123456788",
                mentioned_user=person.user,
                sender_card="UID 123456787",
            )
        select.assert_called_once_with(self.target, "123456789")
        self.assertEqual(self.game.store.bindings(self.target.owner, "gs"), [])
        with patch.object(self.game.public_queries, "client") as select:
            reply = await chronicle(
                self.game, self.target, "gs", "探索123456788", mentioned_user="90004"
            )
        self.assertEqual(reply, "尚未绑定uid")
        select.assert_not_called()
        self.assertEqual(self.game.store.bindings(self.target.owner, "gs"), [])

    async def test_body_and_card_first_bind_consistently_without_mutating_delegate(
        self,
    ) -> None:
        query = SimpleNamespace(
            default_game="gs", request_game_record=AsyncMock(return_value={})
        )
        delegated = replace(self.target, data_user="90003")
        with patch.object(
            self.game.public_queries, "client", return_value=query
        ) as select:
            await chronicle(
                self.game,
                self.target,
                "gs",
                "探索123456788",
                sender_card="UID 123456789",
            )
            await chronicle(
                self.game, self.target, "gs", "探索", sender_card="UID 123456789"
            )
            await chronicle(
                self.game,
                self.target,
                "gs",
                "探索123456787",
                sender_card="UID 123456789",
            )
            card_owner = replace(delegated, user="90004")
            await chronicle(
                self.game, card_owner, "gs", "探索", sender_card="阿贝多 UID: 123456789"
            )
        self.assertEqual(
            [call.args[1] for call in select.call_args_list],
            ["123456788", "123456788", "123456787", "123456789"],
        )
        self.assertEqual(
            self.game.store.bindings(self.target.owner, "gs"), ["123456788"]
        )
        self.assertEqual(self.game.store.bindings(delegated.owner, "gs"), [])
        self.assertEqual(
            self.game.store.bindings(replace(card_owner, data_user="").owner, "gs"),
            ["123456789"],
        )

    async def test_forced_self_cookie_paths_remain_outside_public_selection(
        self,
    ) -> None:
        self.assertTrue(public_role_command("gs", "角色3"))
        self.assertTrue(public_role_command("gs", "深渊12层123456789", True))
        for game, cmd, summary in (
            ("gs", "深渊123456789", True),
            ("gs", "幻想真境剧诗", False),
            ("gs", "七圣查询牌组", False),
            ("sr", "角色卡片", False),
        ):
            self.assertFalse(public_role_command(game, cmd, summary))
        self.game.store.bind(self.target.owner, "gs", "123456788")
        client = SimpleNamespace(get_imaginarium_theater=AsyncMock(return_value={}))
        with (
            patch.object(self.game.public_queries, "client") as public,
            patch.object(self.game.vault, "client", return_value=client) as private,
        ):
            await chronicle(
                self.game,
                self.target,
                "gs",
                "幻想真境剧诗",
                mentioned_user="90003",
                sender_card="123456789",
            )
        public.assert_not_called()
        private.assert_called_once_with(self.target.owner, "gs", "123456788")
