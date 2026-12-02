"""Exercise the fixed export algorithm's legacy IDs without network access."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from migrate import migrate
from yunzai.game import Game
from yunzai.store import Store, parse_records
from yunzai.transport import Target


class LegacyPullIdTests(unittest.TestCase):
    uid = "100000001"
    when = "2025-01-02 03:04:05"
    legacy_base = "1735758245000000000"
    target = Target("qq", "90001", "90002", "", "", "private")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "state.sqlite")
        self.game = Game(self.store)

    def row(self, pool: str, name: str, **extra) -> dict:
        return {
            "uid": self.uid,
            "gacha_type": pool,
            "name": name,
            "item_id": "10000042",
            "item_type": "角色",
            "rank_type": "5",
            "time": self.when,
            **extra,
        }

    def grouped(self, pools: dict) -> bytes:
        return json.dumps({"uid": self.uid, "gachaLog": pools}).encode()

    def export(self) -> dict:
        return self.game.history(self.target, "gs", "导出记录v4").data

    def test_legacy_same_second_uses_fixed_pool_order_and_preserves_each_row(self):
        pools = {
            "302": [self.row("302", "武器池")],
            "301": [self.row("301", "后抽"), self.row("301", "先抽")],
        }
        source = self.grouped(pools)
        self.assertEqual(
            [(row["name"], row["id"]) for _, _, row in parse_records(source, "gs")],
            [
                ("先抽", self.legacy_base),
                ("后抽", self.legacy_base + "000001"),
                ("武器池", self.legacy_base + "000002"),
            ],
        )
        _, counts = self.store.import_records(self.target.owner, "gs", source)
        self.assertEqual(sum(counts.values()), 3)
        self.assertEqual(
            sum(self.store.import_records(self.target.owner, "gs", source)[1].values()),
            0,
        )
        archive = self.export()
        expected = [
            self.legacy_base,
            self.legacy_base + "000001",
            self.legacy_base + "000002",
        ]
        self.assertEqual([v["id"] for v in archive["hk4e"][0]["list"]], expected)
        imported = json.dumps(archive).encode()
        self.assertEqual(
            sum(
                self.store.import_records(self.target.owner, "gs", imported)[1].values()
            ),
            0,
        )
        self.assertEqual(self.export()["hk4e"], archive["hk4e"])

    def test_old_database_keeps_stored_keys_and_reimport_matches_expanded_id(self):
        old_id = "1735758245000"
        canonical = self.legacy_base
        modern = "1735787046000001234"
        existing = [
            self.row("301", "旧档", id=old_id),
            self.row("301", "真实19位", id=modern, time="2025-01-02 03:04:06"),
        ]
        self.store.bind(self.target.owner, "gs", self.uid)
        with self.store.connection(True) as db:
            for row in existing:
                db.execute(
                    "INSERT INTO pulls VALUES(?,?,?,?,?,?)",
                    (
                        self.target.owner,
                        "gs",
                        self.uid,
                        row["id"],
                        "301",
                        json.dumps(row),
                    ),
                )
        self.store = Store(self.store.path)
        self.game = Game(self.store)
        exported = self.export()
        self.assertEqual(
            [row["id"] for row in exported["hk4e"][0]["list"]], [canonical, modern]
        )
        self.assertEqual(
            sum(
                self.store.import_records(
                    self.target.owner, "gs", json.dumps(exported).encode()
                )[1].values()
            ),
            0,
        )
        self.assertEqual(
            [
                row["id"]
                for row in self.store.records(self.target.owner, "gs", self.uid)
            ],
            [old_id, modern],
        )

    def test_legacy_duplicate_13_digit_ids_expand_in_export_only(self):
        old_id = "1735758245000"
        rows = [self.row("301", name, id=old_id) for name in ("后抽", "先抽")]
        self.store.import_records(self.target.owner, "gs", self.grouped({"301": rows}))
        self.assertEqual(
            [
                row["id"]
                for row in self.store.records(self.target.owner, "gs", self.uid)
            ],
            [old_id, old_id + "000001"],
        )
        self.assertEqual(
            [row["id"] for row in self.export()["hk4e"][0]["list"]],
            [old_id + "000000", old_id + "000001"],
        )

    def test_migration_shares_id_sequence_across_pool_files_and_is_idempotent(self):
        snapshot = self.root / "snapshot"
        path = snapshot / "gachaJson" / self.target.user / self.uid
        path.mkdir(parents=True)
        (path / "200.json").write_text(json.dumps([self.row("200", "常驻")]))
        (path / "301.json").write_text(
            json.dumps([self.row("301", "角色番2"), self.row("301", "角色番1")])
        )
        self.assertEqual(
            migrate(snapshot, self.target.account, self.store)["抽卡新增"], 3
        )
        self.assertEqual(
            [(row["name"], row["id"]) for row in self.export()["hk4e"][0]["list"]],
            [
                ("角色番1", self.legacy_base),
                ("角色番2", self.legacy_base + "000001"),
                ("常驻", self.legacy_base + "000002"),
            ],
        )
        self.assertEqual(
            migrate(snapshot, self.target.account, self.store)["抽卡新增"], 0
        )

    def test_standard_archives_keep_rejecting_missing_ids(self):
        record = self.row("301", "标准档")
        archives = (
            {"info": {"uigf_version": "v2.3", "uid": self.uid}, "list": [record]},
            {
                "info": {"version": "v4.0"},
                "hk4e": [{"uid": self.uid, "list": [record]}],
            },
        )
        for archive in archives:
            with self.subTest(archive=archive):
                with self.assertRaisesRegex(ValueError, "有效记录 ID"):
                    self.store.import_record_file(
                        self.target.owner, json.dumps(archive).encode()
                    )
        self.assertEqual(self.store.bindings(self.target.owner, "gs"), [])
        with self.assertRaisesRegex(ValueError, "有效记录 ID"):
            parse_records(
                self.grouped({"301": [self.row("301", "无效时间", time="invalid")]}),
                "gs",
            )

    def test_short_and_expanded_existing_keys_survive_export_and_reimport(self):
        short = self.legacy_base[:13]
        long = self.legacy_base
        rows = [
            self.row("301", "角色", id=short),
            self.row("302", "武器", id=long, item_id="11501", item_type="武器"),
        ]
        self.store.bind(self.target.owner, "gs", self.uid)
        with self.store.connection(True) as db:
            db.executemany(
                "INSERT INTO pulls VALUES(?,?,?,?,?,?)",
                [
                    (
                        self.target.owner,
                        "gs",
                        self.uid,
                        row["id"],
                        row["gacha_type"],
                        json.dumps(row),
                    )
                    for row in rows
                ],
            )
        archive = self.export()
        self.assertEqual(
            [row["id"] for row in archive["hk4e"][0]["list"]], [short, long]
        )
        raw = json.dumps(archive).encode()
        for owner, expected in ((self.target.owner, 0), ("new-owner", 2)):
            self.assertEqual(
                sum(self.store.import_records(owner, "gs", raw)[1].values()), expected
            )
            self.assertEqual(
                [
                    (row["id"], row["item_id"])
                    for row in self.store.records(owner, "gs", self.uid)
                ],
                [(short, "10000042"), (long, "11501")],
            )

    def test_single_record_refresh_prefers_its_exact_stored_key(self):
        short = self.legacy_base[:13]
        long = self.legacy_base
        rows = [self.row("301", "短档", id=short), self.row("301", "长档", id=long)]
        raw = json.dumps({"hk4e": [{"uid": self.uid, "list": rows}]}).encode()
        self.assertEqual(
            sum(self.store.import_records(self.target.owner, "gs", raw)[1].values()), 2
        )
        updated = [self.row("301", "更新短档", id=short)]
        raw = json.dumps({"hk4e": [{"uid": self.uid, "list": updated}]}).encode()
        self.store.import_records(self.target.owner, "gs", raw, refresh=True)
        self.assertEqual(
            {
                row["id"]: row["name"]
                for row in self.store.records(self.target.owner, "gs", self.uid)
            },
            {short: "更新短档", long: "长档"},
        )

    def test_local_pool_merge_does_not_apply_attachment_size_limit(self):
        snapshot = self.root / "snapshot"
        path = snapshot / "gachaJson" / self.target.user / self.uid
        path.mkdir(parents=True)
        pools = {"301": [self.row("301", "角色")], "302": [self.row("302", "武器")]}
        limit = 0
        for pool, rows in pools.items():
            data = json.dumps(rows).encode()
            (path / f"{pool}.json").write_bytes(data)
            limit = max(limit, len(data))
        combined = self.grouped(pools)
        self.assertGreater(len(combined), limit)
        with patch("yunzai.store.LIMIT", limit):
            with self.assertRaisesRegex(ValueError, "文件超过"):
                self.store.import_records(self.target.owner, "gs", combined)
            self.assertEqual(
                migrate(snapshot, self.target.account, self.store)["抽卡新增"], 2
            )
