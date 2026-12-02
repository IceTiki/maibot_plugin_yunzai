from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from migrate import migrate
from tools.export_ranks import export
from yunzai.legacy import rank_snapshot
from yunzai.game import Game
from yunzai.transport import Target
from yunzai.store import Store


class RankOwnershipImportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "test.sqlite3")

    def owners(self) -> list[tuple[str, str, str]]:
        with self.store.connection() as db:
            return db.execute(
                "SELECT account,uid,qq FROM rank_uid_owners ORDER BY account,uid"
            ).fetchall()

    def test_export_ownership_without_migrating_other_fields(self) -> None:
        cfg = "miao:rank:200:cfg"
        board = "miao:rank:200:mark:10000042"
        own = "miao:rank:uid-info:100000001"
        not_on_board = "miao:rank:uid-info:1800000002"
        unowned = "miao:rank:uid-info:100000004"
        expired = "miao:rank:uid-info:100000005"
        responses = {
            ("--scan", "--pattern", "miao:rank:*"): [
                own,
                expired,
                cfg,
                board,
                not_on_board,
                unowned,
                own,
                "miao:rank:uid-info:invalid",
            ],
            ("GET", cfg): ['{"status":0,"timestamp":1700000000000}'],
            ("ZRANGE", board, "0", "-1"): ["100000001"],
            ("GET", own): ['{"qq":"12345","uidType":"ck","totalCount":16}'],
            ("GET", not_on_board): ['{"qq":67890,"uidType":"bind"}'],
            ("GET", unowned): ['{"qq":"","uidType":"bind"}'],
            ("GET", expired): [""],
            ("TTL", own): ["123"],
            ("TTL", not_on_board): ["-1"],
        }
        with patch(
            "tools.export_ranks.query", side_effect=lambda _, *cmd: responses[cmd]
        ) as query:
            with patch("tools.export_ranks.time.time", return_value=2000000000):
                data = export(["valkey-cli"])
        self.assertEqual(query.call_count, len(responses))
        self.assertEqual(data["uid_owners"], {
            "100000001": {"qq": "12345", "credential_rank": True, "expires": 2000000123},
            "1800000002": {"qq": "67890", "credential_rank": False, "expires": None},
        })
        (self.root / "PlayerData").mkdir()
        path = self.root / "ranks.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(
            migrate(self.root, "first", self.store, ranks=path)["群排行成员新增"], 1
        )
        self.assertEqual(
            self.owners(),
            [("first", "100000001", "12345"), ("first", "1800000002", "67890")],
        )

    def test_old_snapshot_and_reimport_preserve_new_owners_per_account(self) -> None:
        snapshot = {
            "version": 1,
            "groups": {"200": {"members": {"1102": ["100000001"]}}},
        }
        self.assertEqual(rank_snapshot(self.store, "first", snapshot), 1)
        self.assertEqual(self.owners(), [])
        snapshot["uid_owners"] = {"100000001": "12345"}
        self.assertEqual(rank_snapshot(self.store, "first", snapshot), 0)
        with self.store.connection(True) as db:
            db.execute(
                "UPDATE rank_uid_owners SET qq=? WHERE account=? AND uid=?",
                ("67890", "first", "100000001"),
            )
        self.assertEqual(rank_snapshot(self.store, "first", snapshot), 0)
        self.assertEqual(rank_snapshot(self.store, "second", snapshot), 1)
        self.assertEqual(
            self.owners(),
            [("first", "100000001", "67890"), ("second", "100000001", "12345")],
        )

    def test_rank_qualification_expires_and_does_not_grant_account_access(self):
        service = Game(self.store)
        rank = service.community.rankings
        rank.entry_limit = lambda: 2
        uid = "100000011"
        first = Target("qq", "bot", "123", "grp", "", "")
        second = Target("qq", "bot", "456", "grp", "", "")
        snapshot = {
            "version": 1, "groups": {}, "uid_owners": {
                uid: {"qq": first.user, "credential_rank": True, "expires": 100},
            },
        }
        rank_snapshot(self.store, "bot", snapshot)
        with patch("yunzai.rankings.time.time", return_value=99):
            self.assertEqual(rank.qualified("bot", "gs", {uid}), {uid})
            self.assertFalse(rank.qualified("other", "gs", {uid}))
            self.assertEqual(service.vault.uids(first.owner, "gs"), [])
        with patch("yunzai.rankings.time.time", return_value=100):
            self.assertFalse(rank.qualified("bot", "gs", {uid}))
            rank.record_uid_owner(first, uid)
            rank.record_uid_owner(second, uid)
            self.assertEqual(self.owners(), [("bot", uid, first.user)])
            rank.record_uid_owner(second, uid, credential_rank=True)
            self.assertEqual(self.owners(), [("bot", uid, second.user)])

    def test_invalid_association_rolls_back_other_rows(self) -> None:
        rank_snapshot(self.store, "first", {"version": 1, "groups": {}})
        with self.assertRaisesRegex(ValueError, "QQ"):
            rank_snapshot(
                self.store,
                "first",
                {
                    "version": 1,
                    "groups": {},
                    "uid_owners": {"100000001": 12345, "100000002": "invalid"},
                },
            )
        self.assertEqual(self.owners(), [])
