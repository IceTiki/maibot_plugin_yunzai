"""Exercise the pinned genshin weapon-page command aliases."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from yunzai.chronicle import chronicle
from yunzai.game import Game
from yunzai.store import Store
from yunzai.transport import Target


class WeaponViewTests(unittest.IsolatedAsyncioTestCase):
    uid = "123456789"

    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.game = Game(Store(Path(temporary.name) / "game.sqlite"))
        self.target = Target("qq", "90001", "90002", "81001", "fixture", "")
        self.game.store.bind(self.target.owner, "gs", self.uid)

    async def run_weapon_command(self, command: str, avatars: list[dict]):
        request = AsyncMock(return_value={"list": avatars})
        client = SimpleNamespace(default_game="gs", request_game_record=request)
        with patch.object(
            self.game.public_queries, "client", return_value=client
        ) as select:
            result = await chronicle(self.game, self.target, "gs", command)
        select.assert_called_once_with(self.target, self.uid)
        self.assertEqual(request.await_args.args[0], "character/list")
        self.assertEqual(request.await_args.kwargs["data"]["role_id"], int(self.uid))
        return result

    async def test_star_prefixes_and_explicit_uid_all_keep_the_equipped_list(
        self,
    ) -> None:
        equipped = [{"weapon": {"rarity": rarity}} for rarity in (5, 4, 3, 2)]
        starter = {"weapon": {"rarity": 1}}
        for command in (
            "武器",
            "四星武器",
            "4星武器",
            "五星武器",
            "5星武器",
            "五星武器 " + self.uid,
        ):
            with self.subTest(command=command):
                view = await self.run_weapon_command(command, [starter, *equipped])
                self.assertEqual(view.mode, "weaponList")
                self.assertEqual(view.values["data"]["avatars"], equipped)
                self.assertEqual(view.values["uid"], self.uid)

    async def test_only_starter_weapons_render_an_empty_template(self) -> None:
        view = await self.run_weapon_command("四星武器", [{"weapon": {"rarity": 1}}])
        self.assertEqual(view.mode, "weaponList")
        self.assertEqual(view.values["data"]["avatars"], [])

    async def test_completely_empty_response_keeps_clear_feedback(self) -> None:
        self.assertEqual(await self.run_weapon_command("武器", []), "暂无对应武器记录")
