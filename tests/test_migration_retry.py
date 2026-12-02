from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from migrate import main, migrate, migrate_phrases
from yunzai.diary import save as save_diary
from yunzai.hoyo import Vault, is_overseas_uid
from yunzai.store import Store
from yunzai.chat_tools import ChatTools
from yunzai.legacy import group_schema
from yunzai.subscriptions import ensure_subscriptions, subscribe, subscription_key, unsubscribe
from yunzai.transport import Target


class MigrationRetryTests(unittest.TestCase):
    account = "bot"
    user = "12345"
    original_uid = "100000001"
    next_uid = "100000002"
    current_uid = "100000003"
    avatar_id = "10000042"

    def test_custom_face_phrase_keeps_segment_order_on_migration_retry(self):
        root = self.snapshot / "messageJson"
        media = root / "100" / "mface" / "sticker.gif"
        media.parent.mkdir(parents=True)
        media.write_bytes(b"GIF89a")
        parts = [
            {"type": "text", "text": "甲"},
            {"type": "mface", "file": "100/mface/sticker.gif"},
            {"type": "face", "id": 66},
        ]
        (root / "100.json").write_text(json.dumps({"词": [parts]}), encoding="utf-8")
        self.assertEqual(migrate_phrases(self.store, root, self.account), 1)
        self.assertEqual(migrate_phrases(self.store, root, self.account), 0)
        with self.store.connection() as db:
            payload, = db.execute("SELECT parts FROM phrases").fetchone()
        self.assertEqual(json.loads(payload), [
            {"type": "text", "data": {"text": "甲"}},
            {"type": "image", "data": {"file": "base64://R0lGODlh"}},
            {"type": "face", "data": {"id": "66"}},
        ])

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.snapshot = Path(temporary.name) / "snapshot"
        self.store = Store(Path(temporary.name) / "plugin.sqlite3")
        self.owner = Target("qq", self.account, self.user, "", "", "").owner

    def write_json(self, path: Path, content: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")

    def panel_snapshot(self, level: int, **metadata: int) -> None:
        self.write_json(
            self.snapshot / "PlayerData" / "gs" / f"{self.original_uid}.json",
            {
                "avatars": {self.avatar_id: {"id": self.avatar_id, "level": level}},
                **metadata,
            },
        )

    def pull_snapshot(self, *ids: str) -> None:
        self.write_json(
            self.snapshot / "gachaJson" / self.user / self.original_uid / "301.json",
            [
                {
                    "id": record_id,
                    "item_id": self.avatar_id,
                    "time": "2025-04-01 08:00:00",
                }
                for record_id in ids
            ],
        )

    def credential_snapshot(self, roles: dict[str, list[str | dict]]) -> None:
        old = self.snapshot / "db" / "data.db"
        old.parent.mkdir(parents=True)
        with closing(sqlite3.connect(old)) as source, source:
            source.execute(
                "CREATE TABLE Users(id TEXT,type TEXT,games TEXT,ltuids TEXT)"
            )
            source.execute("CREATE TABLE MysUsers(ltuid TEXT,ck TEXT,uids TEXT)")
            source.execute(
                "INSERT INTO Users VALUES(?,?,?,?)", (self.user, "qq", "{}", "1")
            )
            source.execute(
                "INSERT INTO MysUsers VALUES(?,?,?)",
                ("1", "fixture-old", json.dumps(roles)),
            )

    def test_credential_regions_follow_full_game_specific_uid_prefixes(self) -> None:
        regions = {
            "gs": {"500000001": "cn", "800000001": "os", "1800000001": "os"},
            "sr": {"100000001": "cn", "600000001": "os", "1800000001": "os"},
            "zzz": {
                "60000001": "cn",
                "800000001": "cn",
                "1000000001": "os",
                "1300000001": "os",
                "1500000001": "os",
                "1700000001": "os",
            },
        }
        self.credential_snapshot(
            {game: [{"uid": uid} for uid in rows] for game, rows in regions.items()}
        )
        counts = migrate(self.snapshot, self.account, self.store, credentials=True)
        self.assertEqual(counts["凭据绑定"], sum(map(len, regions.values())))
        vault = Vault(self.store)
        for game, rows in regions.items():
            for uid, region in rows.items():
                with self.subTest(game=game, uid=uid):
                    self.assertEqual(is_overseas_uid(game, uid), region == "os")
                    self.assertEqual(vault.credential(self.owner, game, uid)[0], region)

    def test_repair_old_region_without_replacing_rebound_or_deleted_accounts(self):
        restored_uid, deleted_uid = "1800000001", "1800000002"
        rebound_uid, never_migrated_uid = "1800000003", "1800000004"
        zzz_uid = "60000001"
        legacy_roles = {
            "gs": [restored_uid, deleted_uid, rebound_uid],
            "zzz": [zzz_uid],
        }
        self.credential_snapshot(
            {**legacy_roles, "gs": [*legacy_roles["gs"], never_migrated_uid]}
        )
        vault = Vault(self.store)
        vault.save(self.owner, "gs", restored_uid, "cn", "fixture-old")
        vault.save(self.owner, "gs", rebound_uid, "cn", "fixture-rebound")
        vault.save(self.owner, "gs", never_migrated_uid, "cn", "fixture-old")
        vault.save(self.owner, "zzz", zzz_uid, "os", "fixture-old")
        with self.store.connection(True) as db:
            db.execute("CREATE TABLE migration_receipts(key TEXT PRIMARY KEY)")
            for game, roles in legacy_roles.items():
                for uid in roles:
                    receipt = json.dumps(
                        ["credential", self.owner, game, uid], separators=(",", ":")
                    )
                    db.execute("INSERT INTO migration_receipts VALUES(?)", (receipt,))
            blob = db.execute(
                "SELECT secret FROM accounts WHERE owner=? AND game='gs' AND uid=?",
                (self.owner, restored_uid),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO account_state VALUES(?,?,?,?,?,?)",
                (
                    self.owner,
                    "gs",
                    restored_uid,
                    hashlib.sha256(blob).hexdigest(),
                    "失效",
                    1,
                ),
            )

        counts = migrate(self.snapshot, self.account, self.store, credentials=True)
        self.assertEqual((counts["凭据绑定"], counts["凭据区服修正"]), (0, 2))
        self.assertEqual(
            vault.credential(self.owner, "gs", restored_uid), ("os", "fixture-old")
        )
        self.assertEqual(
            vault.credential(self.owner, "zzz", zzz_uid), ("cn", "fixture-old")
        )
        self.assertEqual(
            vault.credential(self.owner, "gs", rebound_uid), ("cn", "fixture-rebound")
        )
        self.assertNotIn(deleted_uid, vault.uids(self.owner, "gs"))
        with self.store.connection() as db:
            secret = db.execute(
                "SELECT secret FROM accounts WHERE owner=? AND game='gs' AND uid=?",
                (self.owner, restored_uid),
            ).fetchone()[0]
            self.assertEqual(secret, blob)
            self.assertIsNone(db.execute("SELECT 1 FROM account_state").fetchone())

        counts = migrate(self.snapshot, self.account, self.store, credentials=True)
        self.assertEqual(counts["凭据区服修正"], 0)
        self.assertEqual(
            vault.credential(self.owner, "gs", never_migrated_uid)[0], "cn"
        )

    def test_retry_keeps_local_panel_and_does_not_restore_deleted_panel(self) -> None:
        self.panel_snapshot(20)
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["角色面板"], 1
        )

        self.store.save_avatars(
            "gs",
            self.original_uid,
            {self.avatar_id: {"id": self.avatar_id, "level": 90}},
        )
        self.panel_snapshot(40)
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["角色面板"], 0
        )
        self.assertEqual(
            self.store.avatars("gs", self.original_uid)[self.avatar_id]["level"], 90
        )

        with self.store.connection(True) as db:
            db.execute(
                "DELETE FROM avatars WHERE game=? AND uid=?", ("gs", self.original_uid)
            )
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(self.store.avatars("gs", self.original_uid), {})

    def test_player_times_backfill_retries_and_deletion(self) -> None:
        self.panel_snapshot(20)
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(self.store.player_profile_times("gs", self.original_uid), {})

        profile_time = 1743465600000
        mys_time = 1743379200000
        self.panel_snapshot(20, _profile=profile_time, _mys=mys_time)
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["角色面板"], 0
        )
        self.assertEqual(
            self.store.player_profile_times("gs", self.original_uid),
            {"profile": profile_time, "mys": mys_time},
        )

        self.store.save_avatars(
            "gs", self.original_uid,
            {self.avatar_id: {"id": self.avatar_id, "level": 90}},
            profile_time=profile_time + 1000,
        )
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(
            self.store.player_profile_times("gs", self.original_uid),
            {"profile": profile_time + 1000, "mys": mys_time},
        )

        with self.store.connection(True) as db:
            db.execute(
                "DELETE FROM avatars WHERE game=? AND uid=?",
                ("gs", self.original_uid),
            )
        self.assertEqual(self.store.player_profile_times("gs", self.original_uid), {})
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(self.store.avatars("gs", self.original_uid), {})
        self.assertEqual(self.store.player_profile_times("gs", self.original_uid), {})

    def test_player_times_first_upgrade_respects_prior_deletion(self) -> None:
        self.panel_snapshot(20)
        migrate(self.snapshot, self.account, self.store)
        with self.store.connection(True) as db:
            db.execute("DELETE FROM avatars")
        self.panel_snapshot(20, _profile=1743465600000, _mys=1743379200000)
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(self.store.avatars("gs", self.original_uid), {})
        self.assertEqual(self.store.player_profile_times("gs", self.original_uid), {})

    def test_retry_preserves_selected_uid_and_does_not_restore_removed_binding(
        self,
    ) -> None:
        legacy_db = self.snapshot / "db" / "data.db"
        legacy_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(legacy_db)) as source, source:
            source.execute(
                "CREATE TABLE Users(id TEXT,type TEXT,games TEXT,ltuids TEXT)"
            )
            profile = {
                "gs": {
                    "uid": self.next_uid,
                    "data": {self.original_uid: {}, self.next_uid: {}},
                }
            }
            source.execute(
                "INSERT INTO Users VALUES(?,?,?,?)",
                (self.user, "qq", json.dumps(profile), ""),
            )
        self.pull_snapshot("10")
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["账号绑定"], 2
        )
        self.assertEqual(
            self.store.bindings(self.owner, "gs"), [self.next_uid, self.original_uid]
        )

        self.store.bind(self.owner, "gs", self.current_uid)
        self.assertEqual(self.store.unbind(self.owner, "gs", 3), self.original_uid)
        migrate(self.snapshot, self.account, self.store)
        self.assertEqual(
            self.store.bindings(self.owner, "gs"), [self.current_uid, self.next_uid]
        )

    def test_retry_adds_new_pull_but_does_not_restore_a_deleted_pull(self) -> None:
        self.pull_snapshot("10", "20")
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["抽卡新增"], 2
        )
        with self.store.connection(True) as db:
            db.execute(
                "DELETE FROM pulls WHERE owner=? AND game=? AND uid=? AND id=?",
                (self.owner, "gs", self.original_uid, "10"),
            )

        self.pull_snapshot("10", "20", "30")
        counts = migrate(self.snapshot, self.account, self.store)
        self.assertEqual(counts["抽卡读取"], 3)
        self.assertEqual(counts["抽卡新增"], 1)
        self.assertEqual(
            [
                row["id"]
                for row in self.store.records(self.owner, "gs", self.original_uid)
            ],
            ["20", "30"],
        )

    def test_failed_import_leaves_neither_rows_nor_receipts(self) -> None:
        self.pull_snapshot("10")
        bad_pool = (
            self.snapshot / "gachaJson" / self.user / self.original_uid / "999.json"
        )
        self.write_json(bad_pool, [{}])
        with self.assertRaises(ValueError):
            migrate(self.snapshot, self.account, self.store)
        self.assertEqual(self.store.records(self.owner, "gs", self.original_uid), [])

        bad_pool.unlink()
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store)["抽卡新增"], 1
        )

    def test_seven_data_categories_survive_failed_import_and_snapshot_restore(
        self,
    ) -> None:
        legacy_db = self.snapshot / "db" / "data.db"
        legacy_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(legacy_db)) as old, old:
            old.execute("CREATE TABLE Users(id TEXT,type TEXT,games TEXT,ltuids TEXT)")
            old.execute(
                "INSERT INTO Users VALUES(?,?,?,?)",
                (self.user, "qq", json.dumps({"gs": {"uid": self.original_uid}}), ""),
            )
        self.panel_snapshot(90)
        self.pull_snapshot("10")
        self.write_json(
            self.snapshot / "messageJson/100.json",
            {"词": [[{"type": "text", "text": "合成词条"}]]},
        )
        ranks = self.snapshot / "ranks.json"
        self.write_json(
            ranks,
            {
                "version": 1,
                "groups": {
                    "100": {
                        "started": 1700000000,
                        "members": {self.avatar_id: [self.original_uid]},
                    }
                },
            },
        )
        self.write_json(
            self.snapshot / "config/config/group.yaml",
            {"100": {"addLimit": 3}},
        )
        push = self.snapshot / "plugins/genshin/config/mys.pushNews.yaml"
        self.write_json(
            push,
            {
                "gsannounceGroup": {self.account: [100], "another-bot": [404]},
                "gsinfoGroup": {self.account: [100]},
                "gsActivityPush": {self.account: [100]},
            },
        )

        def import_snapshot(store: Store) -> Counter:
            return migrate(
                self.snapshot, self.account, store, ranks=ranks, settings=self.snapshot
            )

        def database_state(store: Store) -> tuple[str, ...]:
            with store.connection() as db:
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchall(), [("ok",)]
                )
                return tuple(db.iterdump())

        initial = database_state(self.store)
        bad_panel = self.snapshot / f"PlayerData/gs/{self.next_uid}.json"
        self.write_json(bad_panel, {"uid": self.original_uid})
        with self.assertRaisesRegex(ValueError, "面板快照 UID 不一致"):
            import_snapshot(self.store)
        self.assertEqual(database_state(self.store), initial)
        bad_panel.unlink()

        counts = import_snapshot(self.store)
        for label in (
            "账号绑定",
            "角色面板",
            "抽卡新增",
            "群排行成员新增",
            "词条新增",
            "群配置层",
        ):
            self.assertEqual(counts[label], 1, label)
        self.assertEqual(counts["推送订阅新增"], 3)
        self.assertFalse(self.store.path.with_name("accounts.key").exists())
        target = Target("qq", self.account, self.user, "100", "", "")
        stream = subscription_key(target)
        receipt = json.dumps(
            ["subscription", stream, "gs", "公告"],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self.store.connection(True) as db:
            # Older versions could create a subscription without an import receipt.
            db.execute("DELETE FROM migration_receipts WHERE key=?", (receipt,))
            db.execute(
                "DELETE FROM subscriptions WHERE stream=? AND kind='到期活动'",
                (stream,),
            )
            db.execute(
                "UPDATE subscriptions SET last='77' WHERE stream=? AND kind='资讯'",
                (stream,),
            )
        unsubscribe(self.store, target, "gs", "公告")

        expected = database_state(self.store)
        checkpoint = self.store.path.with_name("checkpoint.sqlite3")
        with self.store.connection() as live:
            with closing(sqlite3.connect(checkpoint)) as backup:
                live.backup(backup)
        self.assertEqual(import_snapshot(self.store)["推送订阅新增"], 0)
        restored = Store(checkpoint)
        self.assertEqual(import_snapshot(restored)["推送订阅新增"], 0)
        self.assertEqual(database_state(self.store), expected)
        self.assertEqual(database_state(restored), expected)
        with restored.connection() as db:
            self.assertEqual(
                db.execute("SELECT stream,kind,last FROM subscriptions").fetchall(),
                [(stream, "资讯", "77")],
            )
        self.assertEqual(subscribe(restored, target, "gs", "公告"), 1)
        with ThreadPoolExecutor(max_workers=2) as workers:
            replay = workers.submit(import_snapshot, restored)
            close = workers.submit(unsubscribe, restored, target, "gs", "公告")
            self.assertEqual(replay.result()["推送订阅新增"], 0)
            close.result()
        self.assertEqual(database_state(restored), expected)

    def test_group_only_import_keeps_source_and_destination_scopes_separate(
        self,
    ) -> None:
        account, group = "1234", "100"
        settings = self.snapshot / "plugins/genshin/config"
        self.write_json(
            self.snapshot / "config/config/group.yaml",
            {
                "default": {"addLimit": 1},
                "1234:default": {"addLimit": 2},
                "100": {"addLimit": 3, "ignored": "no"},
                "1234:100": {"addLimit": 4},
                "5678:100": {"addLimit": 5},
                "1000": {"addLimit": 6},
            },
        )
        self.write_json(settings / "gacha.set.yaml", {"1234:100": {"delMsg": 7}})
        push = settings / "mys.pushNews.yaml"
        news_settings = {
            "pushTime": "不读取的全局配置",
            "gsannounceGroup": {account: [100, 1000], "5678": [100]},
            "srinfoGroup": {account: ["100"]},
        }
        (settings / "mys.set.yaml").write_text("key: [", encoding="utf-8")
        (settings / "role.name.yaml").write_text("key: [", encoding="utf-8")
        legacy_db = self.snapshot / "db/data.db"
        legacy_db.parent.mkdir()
        legacy_db.write_bytes(b"must not open personal database")
        self.panel_snapshot(90)
        self.pull_snapshot("10")
        ranks = self.snapshot / "ranks.json"
        self.write_json(
            ranks,
            {
                "version": 1,
                "groups": {
                    group: {
                        "enabled": False,
                        "started": 1700000000,
                        "members": {self.avatar_id: [self.original_uid]},
                    },
                    "1000": {"members": {"bad": ["bad"]}},
                },
                "uid_owners": {
                    self.original_uid: {"qq": "56789", "credential_rank": True}
                },
            },
        )
        phrases = self.snapshot / "messageJson"
        self.write_json(phrases / "global.json", {"全局": []})
        self.write_json(phrases / "1000.json", {"外群": [["unread"]]})
        for folder in (group, "1000"):
            image = phrases / folder / "image/test.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(folder.encode())
        chosen = phrases / f"{group}.json"
        self.write_json(
            chosen, {"词": [[{"type": "image", "file": "1000/image/test.png"}]]}
        )

        ChatTools(self.store)
        group_schema(self.store)
        ensure_subscriptions(self.store)
        existing_target = Target("qq", account, "12345", "1000", "", "")
        existing_private = Target("qq", account, "12345", "", "", "")
        selected_target = Target("qq", account, "12345", group, "", "")
        with self.store.connection(True) as db:
            db.execute(
                "INSERT INTO phrases(account,grp,word,parts) VALUES(?,?,?,?)",
                (account, "1000", "留在原处", "[]"),
            )
            db.execute(
                "INSERT INTO legacy_groups VALUES(?,?,?)",
                (account, "default", '{"addLimit":8}'),
            )
            db.execute(
                "INSERT INTO news_settings VALUES(?,?)", (account, '{"maxNum":9}')
            )
            db.execute("CREATE TABLE scores(account,grp,game,uid,character)")
            db.execute(
                "INSERT INTO scores VALUES(?,?,?,?,?)",
                (account, "1000", "gs", self.next_uid, self.avatar_id),
            )
        for target in (existing_target, existing_private, selected_target):
            subscribe(self.store, target, "gs", "公告")
        with self.store.connection(True) as db:
            for target, key in (
                (existing_target, "other-stream"),
                (existing_private, "private-stream"),
                (selected_target, "selected-stream"),
            ):
                db.execute(
                    "UPDATE subscriptions SET stream=?,last='77' WHERE stream=?",
                    (key, subscription_key(target)),
                )

        def run() -> Counter:
            return migrate(
                self.snapshot,
                account,
                self.store,
                ranks=ranks,
                settings=self.snapshot,
                group_only=group,
            )

        with self.assertRaisesRegex(ValueError, "媒体文件缺失或超出快照目录"):
            run()
        self.write_json(
            chosen, {"词": [[{"type": "image", "file": "100/image/test.png"}]]}
        )
        with self.store.connection() as db:
            initial = tuple(db.iterdump())
        self.write_json(
            push, {**news_settings, "srinfoGroup": {account: {"100": True}}}
        )
        with self.assertRaisesRegex(ValueError, "群订阅配置须为群号列表"):
            run()
        with self.store.connection() as db:
            self.assertEqual(tuple(db.iterdump()), initial)
        self.write_json(push, news_settings)
        self.assertEqual(
            run(),
            {
                "词条新增": 1,
                "群排行成员新增": 1,
                "群配置层": 2,
                "推送订阅新增": 1,
            },
        )
        self.assertEqual(
            run(),
            {
                "词条新增": 0,
                "群排行成员新增": 0,
                "群配置层": 2,
                "推送订阅新增": 0,
            },
        )
        self.assertFalse(self.store.path.with_name("accounts.key").exists())
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT grp,word FROM phrase_order").fetchall(),
                [(group, "词")],
            )
            self.assertEqual(
                dict(db.execute("SELECT grp,parts FROM phrases")),
                {
                    "1000": "[]",
                    group: '[{"type": "image", "data": {"file": "base64://MTAw"}}]',
                },
            )
            self.assertEqual(
                dict(db.execute("SELECT grp,settings FROM legacy_groups")),
                {
                    "default": '{"addLimit":8}',
                    group: '{"addLimit": 3}',
                    "1234:100": '{"addLimit": 4, "delMsg": 7}',
                },
            )
            self.assertEqual(
                db.execute("SELECT * FROM news_settings").fetchall(),
                [(account, '{"maxNum":9}')],
            )
            self.assertEqual(
                set(db.execute("SELECT stream,game,kind,last FROM subscriptions")),
                {
                    ("other-stream", "gs", "公告", "77"),
                    ("private-stream", "gs", "公告", "77"),
                    (subscription_key(selected_target), "gs", "公告", "77"),
                    (subscription_key(selected_target), "sr", "资讯", ""),
                },
            )
            self.assertEqual(
                db.execute("SELECT grp,enabled FROM rank_groups").fetchall(),
                [(group, 0)],
            )
            self.assertEqual(
                db.execute("SELECT grp,uid,id FROM rank_members").fetchall(),
                [(group, self.original_uid, self.avatar_id)],
            )
            self.assertEqual(
                db.execute("SELECT grp FROM scores").fetchall(), [("1000",)]
            )
            for table in (
                "rank_uid_owners",
                "accounts",
                "bindings",
                "avatars",
                "pulls",
                "aliases",
            ):
                self.assertEqual(
                    db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,), table
                )

    def test_group_only_cli_rejects_unsupported_options_before_opening_database(
        self,
    ) -> None:
        destination = self.store.path.with_name("rejected.sqlite3")
        base = [str(self.snapshot), "--account", "1234", "--database", str(destination)]
        for args in (
            ["--group-only", "global"],
            ["--group-only", "100", "--with-credentials"],
            ["--group-only", "100", "--status-snapshot", "status.json"],
            ["--group-only", "100", "--simulation-snapshot", "simulation.json"],
        ):
            with self.subTest(args=args), patch(
                "sys.argv", ["migrate.py", *base, *args]
            ):
                stderr = StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(error.exception.code, 2)
                self.assertIn("--group-only", stderr.getvalue())
                self.assertFalse(destination.exists())

    def test_retry_preserves_new_diary_and_credential(self) -> None:
        old_diary = {"month_data": {"current_primogems": 100, "current_mora": 200}}
        new_diary = {"month_data": {"current_primogems": 300, "current_mora": 400}}
        self.write_json(
            self.snapshot / "NoteData" / f"{self.original_uid}.json",
            {"2025": {"4": old_diary}},
        )
        legacy_db = self.snapshot / "db" / "data.db"
        legacy_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(legacy_db)) as source, source:
            source.execute(
                "CREATE TABLE Users(id TEXT,type TEXT,games TEXT,ltuids TEXT)"
            )
            source.execute("CREATE TABLE MysUsers(ltuid TEXT,ck TEXT,uids TEXT)")
            source.execute(
                "INSERT INTO Users VALUES(?,?,?,?)", (self.user, "qq", "{}", "1")
            )
            source.execute(
                "INSERT INTO MysUsers VALUES(?,?,?)",
                ("1", "fixture-old", json.dumps({"gs": [self.original_uid]})),
            )
        vault = Vault(self.store)
        vault.keyfile.write_bytes(Fernet.generate_key())
        self.assertEqual(
            migrate(self.snapshot, self.account, self.store, credentials=True)[
                "凭据绑定"
            ],
            1,
        )
        vault.save(self.owner, "gs", self.original_uid, "cn", "fixture-new")
        save_diary(
            self.store, self.account, "gs", self.original_uid, 2025, 4, new_diary
        )
        counts = migrate(self.snapshot, self.account, self.store, credentials=True)
        self.assertEqual(counts["凭据绑定"], 0)
        self.assertEqual(counts["月度札记"], 0)
        self.assertEqual(
            vault.credential(self.owner, "gs", self.original_uid), ("cn", "fixture-new")
        )
        with self.store.connection() as db:
            self.assertEqual(
                json.loads(db.execute("SELECT data FROM diaries").fetchone()[0]),
                new_diary,
            )
        vault.delete(self.owner, "gs", self.original_uid)
        migrate(self.snapshot, self.account, self.store, credentials=True)
        self.assertEqual(vault.uids(self.owner, "gs"), [])
