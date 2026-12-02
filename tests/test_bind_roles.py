"""Replay synthetic HoYoLAB role lists through the atomic authorization flow."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import genshin

from yunzai.hoyo import Vault, authenticate
from yunzai.store import Store


def role(game, uid):
    return SimpleNamespace(game=game, uid=uid)


class BindRolesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "game.sqlite")
        self.vault = Vault(self.store)
        self.owner = '["qq","90001","90002"]'
        self.other = '["qq","90003","90002"]'

    async def authenticate(self, roles, cookie="token=new", *, overseas=False):
        account_service = SimpleNamespace(
            get_game_accounts=AsyncMock(return_value=roles)
        )
        with patch.object(genshin, "Client", return_value=account_service) as client:
            result = await authenticate(self.vault, self.owner, cookie, overseas)
        account_service.get_game_accounts.assert_awaited_once()
        self.assertEqual(client.call_args.kwargs["cookies"], cookie)
        return result

    async def test_first_role_per_game_and_stable_rebind(self) -> None:
        self.store.bind(self.owner, "gs", "123456789")
        self.store.bind(self.other, "sr", "800000099")
        roles = [
            role(genshin.Game.GENSHIN, 100000021),
            role(genshin.Game.STARRAIL, 800000011),
            role(genshin.Game.GENSHIN, 100000022),
            role(genshin.Game.STARRAIL, 800000012),
            role(genshin.Game.ZZZ, 10000023),
            role(genshin.Game.GENSHIN, 100000021),
            role("unsupported", "bad-uid"),
        ]
        self.assertEqual(await self.authenticate(roles), 5)
        self.assertEqual(self.store.bindings(self.owner, "gs")[0], "123456789")
        self.assertEqual(self.store.bindings(self.owner, "sr")[0], "800000011")
        self.assertEqual(self.store.bindings(self.owner, "zzz")[0], "10000023")
        self.assertEqual(self.store.bindings(self.other, "sr"), ["800000099"])
        self.assertEqual(self.vault.uids(self.other, "sr"), [])
        self.assertEqual(
            self.store.numbered_bindings(self.owner, "gs"),
            ["100000021", "100000022", "123456789"],
        )
        self.store.change_numbered_binding(self.owner, "sr", 2, delete=False)
        self.assertEqual(
            await self.authenticate(list(reversed(roles)), "token=retry"), 5
        )
        self.assertEqual(self.store.bindings(self.owner, "sr")[0], "800000012")
        self.assertEqual(self.vault.uids(self.owner, "sr"), ["800000011", "800000012"])
        self.assertEqual(
            self.vault.credential(self.owner, "sr", "800000011")[1], "token=retry"
        )

    async def test_invalid_later_role_does_not_change_existing_credentials(
        self,
    ) -> None:
        self.vault.save(self.owner, "gs", "100000021", "cn", "token=old")
        self.store.bind(self.owner, "gs", "100000021")
        with self.assertRaisesRegex(ValueError, "账号 UID 无效"):
            await self.authenticate(
                [
                    role(genshin.Game.GENSHIN, 100000021),
                    role(genshin.Game.STARRAIL, "invalid"),
                ]
            )
        self.assertEqual(
            self.vault.credential(self.owner, "gs", "100000021")[1], "token=old"
        )
        self.assertEqual(self.vault.uids(self.owner, "sr"), [])
        self.assertEqual(self.store.bindings(self.owner, "gs"), ["100000021"])

    async def test_storage_failure_rolls_back_all_games_and_can_retry(self) -> None:
        self.vault.save(self.owner, "sr", "800000010", "cn", "token=old")
        with self.store.connection(True) as db:
            db.execute(
                """CREATE TRIGGER reject_sr BEFORE INSERT ON bindings WHEN NEW.game='sr'
                BEGIN SELECT RAISE(ABORT,'fixture storage failure'); END"""
            )
        roles = [
            role(genshin.Game.GENSHIN, 100000021),
            role(genshin.Game.STARRAIL, 800000011),
        ]
        with self.assertRaises(sqlite3.IntegrityError):
            await self.authenticate(roles, overseas=True)
        self.assertEqual(self.vault.uids(self.owner, "gs"), [])
        self.assertEqual(self.store.bindings(self.owner, "gs"), [])
        self.assertEqual(self.vault.uids(self.owner, "sr"), ["800000010"])
        with self.store.connection(True) as db:
            db.execute("DROP TRIGGER reject_sr")
        self.assertEqual(await self.authenticate(roles, overseas=True), 2)
        self.assertEqual(self.store.bindings(self.owner, "sr")[0], "800000010")
        self.assertEqual(
            self.vault.credential(self.owner, "sr", "800000011"),
            (genshin.Region.OVERSEAS.value, "token=new"),
        )
