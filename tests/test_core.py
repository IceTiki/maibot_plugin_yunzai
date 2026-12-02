from __future__ import annotations

import base64
import struct
import asyncio
import concurrent.futures
import gzip
import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch
from datetime import timedelta

from maibot_sdk.context import PluginContext, PluginPaths
from plugin import Config, create_plugin
from migrate import migrate
from yunzai.game import Game, PROFILE_PATTERN
from yunzai.media import calculate, card, render_miao
from yunzai.store import Store
from yunzai.transport import Target, decode_attachment

FIX = Path(__file__).parent / "fixtures"
GACHA_SAMPLE_COUNTS = {"200": 600, "301": 2800, "302": 550, "500": 50}
GACHA_SAMPLE_TOTAL = sum(GACHA_SAMPLE_COUNTS.values())


def sample() -> bytes:
    path = FIX / "gacha-anonymous.json.gz"
    if path.exists():
        return gzip.decompress(path.read_bytes())
    raise FileNotFoundError(path)


class GameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "game.sqlite3")

    def test_expiring_events_include_original_banner_and_separate_countdowns(self):
        from datetime import datetime
        from yunzai import news

        now = datetime(2026, 11, 26, 12, tzinfo=news.CN)
        folder = Path(self.tmp.name)
        banner = folder / "banner.png"
        banner.write_bytes(b"fixture-image")
        upcoming = {
            "tag_label": "活动",
            "title": "描述",
            "subtitle": "活动一",
            "end_time": "2026-11-27 13:02:03",
            "banner": "https://upload-bbs.miyoushe.com/example.png",
        }
        old = {**upcoming, "subtitle": "结束", "end_time": "2026-11-26 11:00:00"}
        next_week = {**upcoming, "end_time": "2026-11-29 15:00:00"}
        private = {**upcoming, "subtitle": "活动二", "banner": "file:///private/path"}
        other_section = {**upcoming, "subtitle": "其他公告"}
        data = {
            "data": {
                "list": [
                    {"list": [other_section]},
                    {"list": [upcoming, private, old, next_week]},
                ]
            }
        }
        with (
            patch.object(news, "cached_json", return_value=data),
            patch.object(news, "artwork", return_value=str(banner)) as image,
        ):
            notices = list(news.activity_warning("gs", folder, now).values())
        image.assert_called_once_with(upcoming["banner"], folder)
        self.assertEqual(len(notices), 2)
        self.assertEqual(
            [part["type"] for part in notices[0]], ["text", "image", "text"]
        )
        self.assertEqual(
            notices[0][0]["data"]["text"], "【原神活动即将结束通知】\n活动:活动一"
        )
        self.assertIn("1天1小时2分钟3秒", notices[0][-1]["data"]["text"])
        self.assertEqual([part["type"] for part in notices[1]], ["text", "text"])

    def test_official_livestream_codes_need_no_account(self):
        from yunzai.exchange import codes

        with patch(
            "yunzai.exchange.get",
            side_effect=[
                {"list": []},
                {"navigator": [{"name": "前瞻直播", "app_path": "?act_id=test"}]},
                {"live": {"title": "特别节目", "remain": 0, "code_ver": "v1"}},
                {"code_list": [{"code": "EXAMPLE", "to_get_time": 1700000000}]},
            ],
        ):
            result = codes("sr", "星铁前瞻兑换码")
        self.assertEqual(result.messages[0], result.summary)
        self.assertTrue(result.messages[1].startswith("兑换码过期时间:"))
        self.assertEqual(result.messages[2:], ("EXAMPLE",))
        self.assertEqual(result.summary, "特别节目-直播兑换码")

    def test_differences_document_covers_pinned_registrations(self):
        docs = FIX.parents[1] / "docs"
        expected = sorted(
            (e["module"], e["handler"], e["line"])
            for e in json.loads((docs / "upstream-entries.json").read_bytes())
        )
        documented = []
        for section in (docs / "differences.md").read_text("utf8").split("\n### ")[1:]:
            module = section.splitlines()[0]
            for row in section.splitlines():
                if not row.startswith("| " + chr(96)):
                    continue
                for handler, lines in re.findall(
                    r"\x60([^\x60]+)\x60（([\d, ]+)）", row.split("|")[1]
                ):
                    documented.extend(
                        (module, handler, int(line)) for line in lines.split(",")
                    )
        self.assertEqual(sorted(documented), expected)

    def test_wish_archives_keep_every_game_uid_and_pool(self):
        from yunzai.game import export_wishes

        time = "2025-01-02 03:04:05"
        record_id = "1780000000000000001"
        gs = {"id": record_id, "gacha_type": 400, "item_id": 10000042, "time": time}
        sr = {
            "id": record_id,
            "gacha_type": 21,
            "gacha_id": 2003,
            "item_id": 1005,
            "time": time,
        }
        archive = {
            "info": {"version": "v4.1"},
            "hk4e": [
                {"uid": 600000001, "timezone": -5, "lang": "en-us", "list": [gs]},
                {"uid": "100000002", "timezone": 8, "list": [gs]},
            ],
            "hkrpg": [{"uid": 600000001, "timezone": 0, "list": [sr]}],
            "nap": [{"unsupported": True}],
        }
        encoded = json.dumps(archive).encode()
        results = self.store.import_record_file("owner", encoded)
        self.assertEqual(results, {"gs": (2, {"301": 2}), "sr": (1, {"21": 1})})
        self.assertEqual(self.store.bindings("owner", "gs"), ["600000001", "100000002"])
        self.assertEqual(self.store.records("owner", "gs", "100000002")[0]["id"], record_id)
        self.assertEqual(
            self.store.import_record_file("selected", encoded, "sr")["sr"][0], 1
        )
        self.assertEqual(self.store.bindings("selected", "gs"), [])
        self.assertEqual(
            sum(self.store.import_record_file("owner", encoded)["gs"][1].values()), 0
        )

        for game, key, zone in (("gs", "hk4e", -5), ("sr", "hkrpg", 0)):
            rows = self.store.records("owner", game, "600000001")
            exported = export_wishes(game, "600000001", rows, "导出记录v4").data
            account = exported[key][0]
            self.assertEqual(account["timezone"], zone)
            self.assertEqual(account["list"][0]["time"], time)
            self.assertEqual(account["list"][0]["id"], record_id)
            self.assertNotIn("_archive_timezone", account["list"][0])
            if game == "gs":
                self.assertEqual(account["lang"], "en-us")
                self.assertEqual(account["list"][0]["gacha_type"], "400")
                self.assertEqual(account["list"][0]["uigf_gacha_type"], "301")
            else:
                self.assertEqual(exported["info"]["version"], "v4.1")
                self.assertEqual(account["list"][0]["gacha_id"], "2003")
                legacy = export_wishes(game, "600000001", rows, "导出记录v2").data
                self.assertEqual(legacy["info"]["version"], "v4.1")
                self.assertEqual(legacy[key], exported[key])
            self.assertEqual(
                self.store.import_records("reimport", game, json.dumps(exported).encode())[
                    0
                ],
                1,
            )

        archive["hkrpg"][0]["list"][0]["uid"] = "600000002"
        with self.assertRaisesRegex(ValueError, "UID 不一致"):
            self.store.import_record_file("rollback", json.dumps(archive).encode())
        self.assertEqual(self.store.bindings("rollback", "gs"), [])

    def test_wish_legacy_versions_and_missing_item_metadata_roundtrip(self):
        from yunzai.game import export_wishes

        uid = "700000001"
        time = "2025-01-02 03:04:05"
        row = {"id": "555", "gacha_type": "301", "name": "刻晴", "time": time}
        data = {"info": {"uid": uid, "uigf_version": "v2.3"}, "list": [row]}
        self.store.import_record_file("owner", json.dumps(data).encode())
        rows = self.store.records("owner", "gs", uid)
        self.assertEqual(
            export_wishes("gs", uid, rows, "导出记录v2").data["info"]["uigf_version"],
            "v2.3",
        )
        saved = export_wishes("gs", uid, rows, "导出记录v3").data
        self.assertEqual(saved["info"]["uigf_version"], "v3.0")
        self.assertEqual(saved["info"]["region_time_zone"], 1)
        self.assertEqual(saved["list"][0]["item_id"], "10000042")
        self.assertEqual(saved["list"][0]["rank_type"], "5")
        row.update(id="556", gacha_type="500")
        self.store.import_record_file("owner", json.dumps(data).encode())
        mixed = export_wishes(
            "gs", uid, self.store.records("owner", "gs", uid), "导出记录v2"
        ).data
        self.assertEqual(mixed["info"]["uigf_version"], "v3.0")
        self.assertEqual(
            self.store.import_records("legacy", "gs", json.dumps(mixed).encode())[0], 2
        )

        row.update(gacha_type="11", item_id="1005", name="卡芙卡", gacha_id="2003")
        self.store.import_record_file("owner", json.dumps(data).encode())
        saved = export_wishes(
            "sr", uid, self.store.records("owner", "sr", uid), "导出记录v2"
        ).data
        self.assertEqual(saved["info"]["srgf_version"], "v1.0")
        self.assertNotIn("uigf_version", saved["info"])
        self.assertEqual(
            self.store.import_records("legacy", "sr", json.dumps(saved).encode())[0], 1
        )
        with self.assertRaisesRegex(ValueError, "星铁"):
            self.store.import_records("legacy", "gs", json.dumps(saved).encode())

    def test_atomic_import_and_roundtrip(self):
        raw = sample()
        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            results = list(
                executor.map(
                    lambda _: self.store.import_records("one", "gs", raw), range(2)
                )
            )
        self.assertEqual(
            sum(sum(count.values()) for _, count in results), GACHA_SAMPLE_TOTAL
        )
        self.assertEqual(
            dict(max((count for _, count in results), key=lambda c: sum(c.values()))),
            GACHA_SAMPLE_COUNTS,
        )
        self.assertEqual(self.store.records("two", "gs", "100000001"), [])
        records = self.store.records("one", "gs", "100000001")
        packed = json.dumps({"hk4e": [{"uid": "100000001", "list": records}]}).encode()
        self.assertEqual(
            self.store.import_records("two", "gs", packed)[0], GACHA_SAMPLE_TOTAL
        )
        self.assertEqual(self.store.records("two", "gs", "100000001"), records)
        invalid = json.loads(raw)
        invalid["gachaLog"]["500"][-1]["uid"] = "999999999"
        with self.assertRaises(ValueError):
            self.store.import_records("bad", "gs", json.dumps(invalid).encode())
        self.assertEqual(self.store.bindings("bad", "gs"), [])

    def test_hysilens_dot_keeps_worker_json_valid(self):
        avatar = json.loads((FIX / "hysilens.json").read_bytes())
        result = calculate("panel", game="sr", avatar=avatar)
        self.assertEqual(float(result["mark"]), 72.5)
        self.assertAlmostEqual(result["damage"][3]["avg"], 15739.928879940115, places=8)
        self.assertEqual(result["rank_damage"], result["damage"][3]["avg"])

    def test_reference_calc(self):
        result = calculate(
            "panel", avatar=json.loads((FIX / "keqing.json").read_bytes())
        )
        expected = json.loads((FIX / "keqing-reference.json").read_bytes())
        self.assertAlmostEqual(result["attr"]["atk"], expected["atk"], places=8)
        self.assertEqual(result["mark"], expected["mark"])
        self.assertEqual(len(result["damage"]), len(expected["damage"]))
        for row, (crit, avg) in zip(result["damage"], expected["damage"]):
            self.assertAlmostEqual(row["dmg"], crit, places=8)
            self.assertAlmostEqual(row["avg"], avg, places=8)
        self.assertEqual(calculate("lookup", name="克拉拉", game="sr")["game"], "sr")

    def test_file_mount_boundary(self):
        root = Path(self.tmp.name) / "cache"
        root.mkdir()
        (root / "a").write_bytes(b"{}")
        self.assertEqual(
            decode_attachment({"data": {"file": "/qq/tmp/a"}}, "/qq/tmp", str(root)),
            b"{}",
        )
        with self.assertRaises(ValueError):
            decode_attachment(
                {"data": {"file": "/qq/tmp/../game.sqlite3"}}, "/qq/tmp", str(root)
            )

    def test_signed_file_link(self):
        from yunzai.transport import download_qq_file

        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b"{}"
        with patch("yunzai.transport.build_opener", return_value=opener):
            self.assertEqual(
                download_qq_file("http://1.2.3.4/asn.com/file?rkey=test"), b"{}"
            )
            for link in [
                "http://127.0.0.1/asn.com/f?rkey=test",
                "http://1.2.3.4/other?rkey=test",
                "http://1.2.3.4/asn.com/file",
            ]:
                with self.assertRaises(ValueError):
                    download_qq_file(link)
        opener.open.assert_called_once()

    def test_simulation_snapshot_resumes_pity_and_does_not_rewind(self):
        import time
        from yunzai.simulation import simulate

        source = Path(self.tmp.name) / "source"
        (source / "PlayerData").mkdir(parents=True)
        now = int(time.time())
        legacy = {"num5": 0, "num4": 0, "isUp5": 0, "isUp4": 0}
        state = {
            "role": legacy,
            "permanent": legacy,
            "weapon": {**legacy, "num5": 80, "type": 2, "lifeNum": 2},
            "week": {"num": 1, "expire": now + 86400},
            "today": {"num": 10, "weaponNum": 0, "star": [], "expire": now + 600},
        }
        record = {"user": "12345", "chat": "100", "expires": now + 3600, "state": state}
        snapshot = source.parent / "wishes.json"
        snapshot.write_text(
            json.dumps(
                {
                    "version": 1,
                    "sessions": [
                        record,
                        {**record, "chat": "private", "expires": now - 1},
                    ],
                }
            )
        )
        target = Target("qq", "bot", "12345", "100", "stream", "")

        def import_snapshot():
            return migrate(source, "bot", self.store, simulations=snapshot)[
                "模拟十连会话新增"
            ]

        self.assertEqual(import_snapshot(), 1)
        self.assertIn(
            "累计0抽无五星", simulate(self.store, target, "武器十连", False, 1)
        )
        draw = simulate(self.store, target, "武器十连", False, 1, separate=True).values[
            "data"
        ]
        guaranteed = next(r for r in draw["list"] if r["index"] == 1)
        self.assertTrue(guaranteed["isBing"])
        self.assertEqual(guaranteed["num"], 81)
        self.assertEqual(import_snapshot(), 0)
        with self.store.connection() as db:
            current = json.loads(
                db.execute("SELECT data FROM simulations").fetchone()[0]
            )
            self.assertEqual(current["weapon_draws"], 10)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM simulations").fetchone()[0], 1
            )
        other = Target("qq", "bot", "12345", "", "stream", "")
        self.assertEqual(
            simulate(self.store, other, "十连", False, 1).mode, "simulation"
        )

    def test_migrate_generated_miao_settings_without_replacing_local_options(self):
        from yunzai.admin import Admin
        from yunzai.legacy import import_settings

        root = Path(self.tmp.name)
        cfg = root / "plugins/miao-plugin/config/cfg.js"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(
            "export const teamCalc = true\nexport const rankNumber = 21\n"
            "export const roleCombat = true\nexport const help = false\n"
            "export const profileServer = '032'\n"
            'export const srProfileServer = "24"\n'
            "export const charPic = false\nexport const notReleasedData = true\n"
            "export const avatarCard = custom()\n",
            encoding="utf8",
        )
        self.assertEqual(import_settings(self.store, "bot", root)["喵喵设置新增"], 8)
        admin = Admin(self.store)
        self.assertEqual(
            admin.overrides,
            {
                "team_calc": True,
                "rank_number": 21,
                "theater_summary": True,
                "generic_help": False,
                "profile_server": "032",
                "sr_profile_server": "24",
                "char_pic": False,
                "not_released_data": True,
            },
        )
        admin.command(SimpleNamespace(), "喵喵设置组队关闭", True)
        admin.command(SimpleNamespace(), "喵喵设置星铁面板服务4", True)
        admin.command(SimpleNamespace(), "喵喵设置图片开启", True)
        admin.command(SimpleNamespace(), "喵喵设置未实装关闭", True)
        self.assertEqual(import_settings(self.store, "bot", root)["喵喵设置新增"], 0)
        self.assertFalse(Admin(self.store).overrides["team_calc"])
        self.assertEqual(Admin(self.store).overrides["sr_profile_server"], "4")
        self.assertTrue(Admin(self.store).overrides["char_pic"])
        self.assertFalse(Admin(self.store).overrides["not_released_data"])

    def test_migrate_settings_and_rank_members(self):
        source = Path(self.tmp.name) / "snapshot"
        (source / "data/NoteData").mkdir(parents=True)
        config = source / "config/config/group.yaml"
        config.parent.mkdir(parents=True)
        config.write_text(
            "default:\n  addLimit: 1\n  disable: [欢迎新人]\n", encoding="utf8"
        )
        ranks = source / "ranks.json"
        ranks.write_text(
            json.dumps(
                {
                    "version": 1,
                    "groups": {
                        "100": {
                            "started": 1700000000,
                            "enabled": False,
                            "members": {"10000042": ["100000001"]},
                        }
                    },
                }
            ),
            encoding="utf8",
        )
        self.assertEqual(
            migrate(source / "data", "bot", self.store, ranks=ranks, settings=source)[
                "群排行成员新增"
            ],
            1,
        )
        self.assertEqual(
            migrate(source / "data", "bot", self.store, ranks=ranks, settings=source)[
                "群排行成员新增"
            ],
            0,
        )
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT enabled,started FROM rank_groups").fetchone(),
                (0, 1700000000),
            )
            self.assertEqual(
                json.loads(
                    db.execute("SELECT settings FROM legacy_groups").fetchone()[0]
                )["addLimit"],
                1,
            )

    def test_migrate_payment_reports_isolated_and_idempotent(self):
        from yunzai.payments import Payments
        from yunzai.hoyo import Vault

        source = Path(self.tmp.name) / "source"
        directory = source / "payLog"
        directory.mkdir(parents=True)
        uid = "100000001"
        (directory / "12345.yaml").write_text(
            json.dumps(
                {
                    uid: {
                        "uid": uid,
                        "crystal": 300,
                        "monthData": [
                            {"month": "1月", "payNum": [0, 1, 0, 0, 0, 0, 0, 0]}
                        ],
                    }
                }
            )
        )
        self.assertEqual(migrate(source, "bot", self.store)["充值统计新增"], 1)
        self.assertEqual(migrate(source, "bot", self.store)["充值统计新增"], 0)
        payments = Payments(Vault(self.store))
        own = Target("qq", "bot", "12345", "", "", "").owner
        self.assertEqual(
            payments.cached(own, uid).values["data"]["topData"][0]["value"], "￥30"
        )
        self.assertIsNone(
            payments.cached(Target("qq", "other", "12345", "", "", "").owner, uid)
        )

    def test_migrate_retry_and_rollback(self):
        snap = Path(self.tmp.name) / "source"
        path = snap / "gachaJson" / "12345" / "100000001"
        path.mkdir(parents=True)
        for k, rows in json.loads(sample())["gachaLog"].items():
            (path / f"{k}.json").write_text(json.dumps(rows))
        self.assertEqual(
            migrate(snap, "bot", self.store)["抽卡新增"], GACHA_SAMPLE_TOTAL
        )
        self.assertEqual(migrate(snap, "bot", self.store)["抽卡新增"], 0)
        (path / "999.json").write_text("[{}]")
        with self.assertRaises(ValueError):
            migrate(snap, "other", self.store)
        other = Target("qq", "other", "12345", "", "", "")
        self.assertFalse(self.store.bindings(other.owner, "gs"))


class EntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {
                "plugin": {"enabled": True, "config_version": "0.1.0"},
                "peer_cache": "/cache",
                "mounted_cache": self.tmp.name,
            }
        )
        self.ctx = PluginContext(
            "tiki.yunzai", paths=PluginPaths(Path(self.tmp.name), Path(self.tmp.name))
        )
        self.ctx.send.text = AsyncMock(return_value=True)
        self.ctx.send.image = AsyncMock(return_value=True)
        self.ctx.api.call = AsyncMock(
            return_value={"retcode": 0, "data": {"file": "/cache/file.json"}}
        )
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.event = {
            "platform": "qq",
            "user_id": "12345",
            "stream_id": "private",
            "message": {"account_id": "bot", "user_info": {"user_id": "12345"}},
        }

    async def test_member_notices_preserve_pending_alias_and_use_separate_group_rules(self):
        p = self.plugin
        p.config.welcome = p.config.farewell = True
        event = {**self.event, "group_id": "100"}
        target = Target.read(event)
        p.game.expect(target, "alias", "gs", "刻晴")

        async def notice(kind, member=None):
            message = {
                **event["message"], "is_notify": True,
                "user_info": {"user_id": target.user, "user_cardname": "群名片"},
                "additional_config": {"napcat_notice_type": kind, "napcat_notice_payload": {"user_id": member or target.user}},
                "raw_message": [{"type": "text", "data": "通知文字"}],
            }
            return await p.followup(**{**event, "message": message})

        with patch.object(p.chat_tools, "send_parts", new=AsyncMock()) as welcome:
            self.assertEqual(await notice("group_increase"), {"action": "abort"})
            self.assertEqual(await notice("group_increase"), {"action": "abort"})
            await asyncio.gather(*p.inbox_tasks.values())
            welcome.assert_awaited_once()
            self.assertEqual(welcome.await_args.args[2][0]["data"]["qq"], target.user)
        p.legacy_groups[target.account] = {"100": {"disable": ["欢迎新人"]}}
        self.assertEqual(await notice("group_increase"), {"action": "continue"})
        self.assertEqual(await notice("group_decrease"), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "群名片(12345) 退群了")
        self.assertEqual(await notice("group_decrease", "54321"), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "54321 退群了")
        self.assertEqual(p.game.pending[target.conversation].kind, "alias")

    def snowluma_member_event(
        self, notice, member, operator, *, account="200000001", group="100", subtype=""
    ):
        return {
            "platform": "qq",
            "stream_id": "fixture-notice",
            "message": {
                "account_id": account,
                "message_id": "qq-notice-synthetic",
                "is_notify": True,
                "message_info": {
                    "user_info": {"user_id": operator, "user_cardname": "操作者名片"},
                    "group_info": {"group_id": group},
                    "additional_config": {
                        "napcat_notice_type": notice,
                        "napcat_notice_sub_type": subtype,
                        "napcat_notice_payload": {
                            "notice_type": notice,
                            "sub_type": subtype,
                            "self_id": int(account),
                            "group_id": int(group),
                            "user_id": int(member),
                            "operator_id": int(operator),
                        },
                    },
                },
                "raw_message": [{"type": "text", "data": "合成通知，不用于推断成员"}],
            },
        }

    async def test_snowluma_member_subject_and_group_cooldown(self):
        p = self.plugin
        p.config.welcome = p.config.farewell = True
        first = self.snowluma_member_event(
            "group_increase", "200000111", "200000222", subtype="invite"
        )
        second = self.snowluma_member_event(
            "group_increase", "200000333", "200000222", account="200000002"
        )
        self.ctx.api.call.return_value = {"retcode": 0, "data": {"message_id": 501}}
        self.assertEqual(await p.followup(**first), {"action": "abort"})
        self.assertEqual(await p.followup(**second), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.ctx.api.call.assert_awaited_once()
        self.assertTrue(self.ctx.api.call.await_args.args[0].endswith("group.send_group_msg"))
        self.assertEqual(
            self.ctx.api.call.await_args.kwargs["params"]["message"],
            [
                {"type": "at", "data": {"qq": "200000111"}},
                {"type": "text", "data": {"text": "欢迎新人！"}},
            ],
        )
        another_group = self.snowluma_member_event(
            "group_increase", "200000333", "200000222", group="101"
        )
        self.assertEqual(await p.followup(**another_group), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.api.call.await_args.kwargs["params"]["group_id"], "101")
        p.welcome_until["100"] = 0
        self.assertEqual(await p.followup(**second), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.api.call.await_count, 3)

        kicked = self.snowluma_member_event(
            "group_decrease", "200000111", "200000222", subtype="kick"
        )
        started, release = asyncio.Event(), asyncio.Event()

        async def read_member(*args, **kwargs):
            self.assertEqual(kwargs["user_id"], "200000111")
            started.set()
            await release.wait()
            return {"user_id": "200000111", "card": "离开者名片", "nickname": "离开者昵称"}

        with patch.object(self.ctx.api, "call", new=AsyncMock(side_effect=read_member)):
            try:
                self.assertEqual(
                    await asyncio.wait_for(p.followup(**kicked), timeout=2),
                    {"action": "abort"},
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                self.ctx.send.text.assert_not_awaited()
            finally:
                release.set()
                await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "离开者名片(200000111) 退群了")
        removed_bot = self.snowluma_member_event(
            "group_decrease", "200000001", "200000222", subtype="kick_me"
        )
        self.assertEqual(await p.followup(**removed_bot), {"action": "continue"})
        bad = first["message"]["message_info"]["additional_config"]["napcat_notice_payload"]
        bad.pop("user_id")
        self.assertEqual(await p.followup(**first), {"action": "continue"})
        bad.update(user_id=200000111, group_id=101)
        self.assertEqual(await p.followup(**first), {"action": "continue"})

    async def test_snowluma_invited_self_queues_auto_quit_before_adapter_calls(self):
        p = self.plugin
        p.config.auto_quit = 3
        p.config.welcome = True
        event = self.snowluma_member_event(
            "group_increase", "200000001", "200000222", subtype="invite"
        )
        ordered = []
        started, release = asyncio.Event(), asyncio.Event()

        async def api(action, **kwargs):
            if action.endswith("get_group_member_list"):
                ordered.append("members")
                started.set()
                await release.wait()
                return [
                    {"user_id": "200000001", "role": "member"},
                    {"user_id": "200000222", "role": "owner"},
                ]
            self.assertTrue(action.endswith("set_group_leave"))
            self.assertFalse(kwargs["params"]["is_dismiss"])
            ordered.append("leave")
            return {"retcode": 0}

        async def send(target, message):
            self.assertEqual(message, "禁止拉群，已自动退出")
            ordered.append("notice")

        with (
            patch.object(self.ctx.api, "call", new=AsyncMock(side_effect=api)),
            patch.object(p, "deliver", new=AsyncMock(side_effect=send)),
        ):
            p.config.groups = ["101"]
            self.assertEqual(await p.followup(**event), {"action": "continue"})
            self.ctx.api.call.assert_not_awaited()
            p.config.groups = ["100"]
            try:
                self.assertEqual(
                    await asyncio.wait_for(p.followup(**event), timeout=2),
                    {"action": "abort"},
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertEqual(ordered, ["members"])
            finally:
                release.set()
                await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(ordered, ["members", "notice", "leave"])

    async def test_recall_checks_owner_and_attempts_both_messages_in_background(self):
        p = self.plugin
        message = {
            **self.event["message"],
            "message_id": "102",
            "raw_message": [
                {"type": "reply", "data": {"target_message_id": "101"}},
                {"type": "text", "data": "撤回"},
            ],
        }
        event = {**self.event, "group_id": "100", "message": message}
        self.assertEqual(await p.followup(**event), {"action": "continue"})
        self.ctx.api.call.assert_not_awaited()
        p.config.owners.append(self.event["user_id"])
        self.ctx.api.call.side_effect = [RuntimeError("timeout"), {"retcode": 0}]
        self.assertEqual(await p.followup(**event), {"action": "abort"})
        self.ctx.api.call.assert_not_awaited()
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(
            [call.kwargs["message_id"] for call in self.ctx.api.call.await_args_list],
            ["102", "101"],
        )
        self.assertEqual(self.ctx.send.text.await_args.args[0], "有 1 条消息未能撤回")
        self.ctx.api.call.side_effect = [{"retcode": 100}]
        message["message_id"] = "101"
        self.assertEqual(await p.followup(**event), {"action": "abort"})
        await asyncio.gather(*p.inbox_tasks.values())
        self.assertEqual(self.ctx.api.call.await_count, 3)
        self.assertEqual(self.ctx.send.text.await_count, 2)

    def test_forced_update_aliases_use_owner_only_host_guidance(self):
        from yunzai.admin import PATTERN

        admin, config = self.plugin.admin, self.plugin.config
        for suffix in ("更新", "更新图像", "图像更新"):
            command = "喵喵强制" + suffix
            self.assertRegex("#" + command, PATTERN)
            self.assertEqual(admin.command(config, command, True), admin.command(config, "喵喵" + suffix, True))
            self.assertEqual(admin.command(config, command, False), "只有主人可以使用此命令")
        self.assertNotRegex("#喵喵强制更新日志", PATTERN)

    async def test_host_management_commands_are_safe_and_keep_their_sdk_routes(self):
        from plugin import COMMANDS

        plug = self.plugin
        owner_commands = {
            "#开机": "启动宿主",
            "#重启": "重启宿主",
            "#关机": "停止宿主",
            "#停机": "停止宿主",
            "#停止": "停止宿主",
            "#安装插件": "插件目录",
            "#安装TRSS-Plugin": "插件目录",
            "#安装earth-k": "插件目录",
            "#运行日志25": "指定条数",
            "#错误日志独立检索词": "按关键词",
            "#安静更新": "更新宿主镜像",
            "#静强制更新Guoba-plugin": "对应的 MaiBot 插件",
            "#全部安静强制更新": "宿主镜像和各 MaiBot 插件",
        }
        for text, reply in owner_commands.items():
            with self.subTest(text=text):
                self.assertRegex(text, COMMANDS["admin"])
                plug.config.owners = []
                await plug.admin_command(text=text, **self.event)
                self.assertEqual(
                    self.ctx.send.text.await_args.args[0], "只有主人可以使用此命令"
                )
                plug.config.owners = ["12345"]
                await plug.admin_command(text=text, **self.event)
                self.assertIn(reply, self.ctx.send.text.await_args.args[0])
        self.assertNotIn("独立检索词", str(self.ctx.send.text.await_args_list))

        plug.config.owners = []
        for text, reply in (
            ("#更新日志", "公开更新记录"),
            ("#更新日志TRSS-Plugin", "TRSS 项目"),
        ):
            self.assertRegex(text, COMMANDS["admin"])
            await plug.admin_command(text=text, **self.event)
            self.assertIn(reply, self.ctx.send.text.await_args.args[0])
        with patch.object(plug, "deliver", new_callable=AsyncMock) as deliver:
            for text in ("#喵喵更新日志", "#更新日志miao-plugin"):
                self.assertRegex(text, COMMANDS["admin"])
                await plug.admin_command(text=text, **self.event)
                self.assertEqual(deliver.await_args.args[1].mode, "version")

        for text in (
            "#安装未知插件",
            "#安装OpenAI-Plugin",
            "#安装trss",
            "#更新foo",
            "#全部更新miao",
            "#喵喵强制更新日志",
        ):
            self.assertNotRegex(text, COMMANDS["admin"])
        self.assertNotRegex("#更新面板", COMMANDS["admin"])
        self.assertRegex("#更新面板", COMMANDS["profile"])
        with patch.object(plug.game, "profile", new_callable=AsyncMock) as profile:
            profile.return_value = "面板更新分流"
            await plug.profile_command(text="#更新面板", **self.event)
            await asyncio.gather(*plug.inbox_tasks.values())
            profile.assert_awaited_once()
        self.ctx.api.call.assert_not_awaited()

    async def test_owner_can_update_public_showcase_provider(self):
        from yunzai.admin import Admin

        plug = self.plugin
        plug.set_plugin_config(
            {
                "plugin": {"enabled": True, "config_version": "0.1.0"},
                "profile_server": "332",
                "sr_profile_server": "24",
            }
        )
        admin, config = plug.admin, plug.config
        self.assertEqual(plug.game.profile_server("gs"), "332")
        self.assertIsInstance(admin.command(config, "喵喵设置面板服务2", False), str)
        self.assertIsInstance(admin.command(config, "喵喵设置面板服务2222", True), str)
        self.assertEqual(plug.game.profile_server("gs"), "332")
        result = admin.command(config, "喵喵设置面板服务02", True)
        self.assertEqual(result.values["cfg"]["profile_server"], "02")
        self.assertEqual(plug.game.profile_server("gs"), "02")
        self.assertEqual(plug.game.profile_server("sr"), "24")
        self.assertEqual(Admin(plug.game.store).value(config, "profile_server"), "02")

    async def test_self_join_quit_only_for_complete_unprotected_group(self):
        target = Target("qq", "200000001", "200000001", "101", "test", "")
        p = self.plugin
        p.config.auto_quit = 3
        p.config.owners = ["200000002"]
        member = {"user_id": target.account, "role": "member"}
        api = p.ctx.api.call
        for rows in [
            None,
            [],
            [{}],
            [{**member, "role": "owner"}],
            [member, {"user_id": "200000002", "role": "member"}],
        ]:
            api.return_value = rows
            self.assertFalse(await p.leave_small_group(target))
        self.assertFalse(
            any("set_group_leave" in c.args[0] for c in api.await_args_list)
        )
        api.side_effect = [
            [member, {"user_id": "12345", "role": "owner"}],
            {"retcode": 0},
        ]
        self.assertTrue(await p.leave_small_group(target))
        self.assertFalse(api.await_args.kwargs["params"]["is_dismiss"])

    async def test_public_query_grants_are_explicit_and_revocable(self):
        from maibot_yunzai_services import public_queries

        t = Target.read(self.event)
        subject = "100000002"
        v = self.plugin.game.vault
        pool = self.plugin.game.public_queries
        v.save(t.owner, "gs", "100000001", "cn", "fixture=value")
        await self.plugin.account_command(text="#使用全部ck", **self.event)
        self.assertIn("只有主人", self.ctx.send.text.await_args.args[0])
        self.plugin.config.owners.append(t.user)
        await self.plugin.account_command(text="#使用全部ck", **self.event)
        with self.assertRaises(ValueError):
            pool.client(t, subject)
        await self.plugin.account_command(text="#共享查询CK", **self.event)
        import genshin

        with patch.object(genshin, "Client") as sdk:
            pool.client(t, subject)
            self.assertEqual(sdk.call_args.kwargs["uid"], int(subject))
        for cmd in ("体力", "签到", "月谕圣牌", "导出记录", "cdk-u TEST", "留影"):
            self.assertIsNone(re.fullmatch(public_queries.VISIBLE, cmd))
        v.save(t.owner, "gs", "100000001", "cn", "fixture=changed")
        with self.assertRaises(ValueError):
            pool.client(t, subject)
        await self.plugin.account_command(text="#共享查询CK", **self.event)
        await self.plugin.account_command(text="#取消共享查询CK", **self.event)
        with self.assertRaises(ValueError):
            pool.client(t, subject)
        await self.plugin.account_command(text="#CK代码", **self.event)
        self.assertIn("私聊", self.ctx.send.text.await_args.args[0])

    async def test_exchange_uses_selected_overseas_uid_and_original_reply(self):
        from urllib.parse import parse_qsl, urlsplit
        from plugin import COMMANDS

        p = self.plugin
        owner = Target.read(self.event).owner
        blocked = "兑换码使用只支持国际服uid"

        async def submit(text):
            self.assertIsNotNone(re.fullmatch(COMMANDS["chronicle"], text))
            with patch.object(p, "deliver", new=AsyncMock()) as send:
                self.assertTrue((await p.chronicle_command(text=text, **self.event))[0])
                send.assert_not_awaited()
                await asyncio.gather(*p.inbox_tasks.values())
                send.assert_awaited_once()
                return send.await_args.args[1]

        with patch("maibot_yunzai_services.exchange.build_opener") as opener:
            request = opener.return_value.open
            response = request.return_value.__enter__.return_value
            receipt = "兑换成功，请前往游戏内领取"
            response.read.return_value = json.dumps(
                {"retcode": 0, "data": {"msg": receipt}}
            ).encode()
            for game, prefix, uid, region, biz in (
                ("gs", "原神", "1800000001", "os_asia", "hk4e_global"),
                ("sr", "星铁", "600000001", "prod_official_usa", "hkrpg_global"),
                ("sr", "星铁", "1800000001", "prod_official_asia", "hkrpg_global"),
                ("zzz", "绝区零", "1500000001", "prod_gf_eu", "nap_global"),
            ):
                p.game.store.bind(owner, game, uid)
                p.game.vault.save(owner, game, uid, "os", "fixture=value")
                self.assertEqual(
                    await submit("#" + prefix + "兑换码使用 TEST-1"), receipt
                )
                request.assert_called_once()
                url = urlsplit(request.call_args.args[0].full_url)
                self.assertEqual(url.scheme, "https")
                self.assertEqual(url.path, "/common/apicdkey/api/webExchangeCdkeyHyl")
                self.assertEqual(
                    url.hostname,
                    {
                        "gs": "sg-hk4e-api.hoyolab.com",
                        "sr": "sg-hkrpg-api.hoyolab.com",
                        "zzz": "public-operation-nap.hoyolab.com",
                    }[game],
                )
                params = dict(parse_qsl(url.query))
                self.assertEqual(
                    (
                        params["region"],
                        params["game_biz"],
                        params["uid"],
                        params["cdkey"],
                    ),
                    (region, biz, uid, "TEST-1"),
                )
                request.reset_mock()
            for game, prefix, uid in (
                ("gs", "", "100000001"),
                ("sr", "星铁", "500000001"),
                ("zzz", "绝区零", "12345678"),
            ):
                p.game.store.bind(owner, game, uid)
                self.assertEqual(await submit("#" + prefix + "cdk-u TEST"), blocked)
            request.assert_not_called()
            p.game.store.bind(owner, "gs", "700000001")
            p.game.vault.save(owner, "gs", "700000001", "cn", "fixture=value")
            self.assertIn("授权区服", await submit("#cdk-u TEST"))
            request.assert_not_called()
            p.game.vault.save(owner, "gs", "700000001", "os", "fixture=value")
            response.read.return_value = json.dumps(
                {"retcode": -2017, "message": "兑换码已被使用"}
            ).encode()
            self.assertEqual(
                await submit("#cdk-u TEST"),
                "UID:700000001，米游社接口报错，暂时无法查询：兑换码已被使用",
            )
            request.assert_called_once()
            request.reset_mock()
            for packet, expected in (
                ({"retcode": "0", "data": {"msg": receipt}}, receipt),
                ({"retcode": "-100", "message": "Please login"}, "米游社Cookie已失效"),
                ({"retcode": -2001, "message": "兑换码已失效"}, "兑换码已失效"),
                ({"retcode": -999, "message": "兑换过于频繁"}, "兑换过于频繁"),
                ({"retcode": [], "message": "异常"}, "请在游戏内确认"),
            ):
                with self.subTest(packet=packet):
                    response.read.return_value = json.dumps(packet).encode()
                    self.assertIn(expected, await submit("#cdk-u TEST-1 TEST-2"))
                    request.assert_called_once()
                    params = dict(parse_qsl(urlsplit(request.call_args.args[0].full_url).query))
                    self.assertEqual(params["cdkey"], "TEST-1 TEST-2")
                    request.reset_mock()
            from urllib.error import HTTPError

            request.side_effect = HTTPError("", 429, "Too Many Requests", {}, None)
            self.assertIn("请稍后再试", await submit("#cdk-u TEST"))
            request.assert_called_once()
            request.reset_mock()
            request.side_effect = TimeoutError
            self.assertIn("请在游戏内确认", await submit("#cdk-u TEST"))
            request.assert_called_once()

    async def test_exchange_star_prefix_selects_star_rail_for_live_code_lookup(self):
        with patch(
            "maibot_yunzai_services.chronicle.codes", return_value="直播活动"
        ) as query:
            self.assertTrue(
                (await self.plugin.chronicle_command(text="*原神前瞻兑换码", **self.event))[0]
            )
            query.assert_not_called()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            query.assert_called_once_with("sr", "前瞻兑换码")
            self.assertEqual(self.ctx.send.text.await_args.args[0], "直播活动")

    async def test_exchange_lookup_is_queued_and_respects_group_settings(self):
        from threading import Event

        p = self.plugin
        event = {**self.event, "group_id": "101"}
        started, release = Event(), Event()

        def lookup(game, cmd):
            started.set()
            if not release.wait(3):
                raise TimeoutError
            return "直播活动"

        with (
            patch(
                "maibot_yunzai_services.chronicle.codes", side_effect=lookup
            ) as query,
            patch.object(p, "deliver", new=AsyncMock()) as deliver,
        ):
            p.legacy_groups["bot"] = {"101": {"disable": ["兑换码"]}}
            self.assertFalse(
                (await p.chronicle_command(text="崩三前瞻兑换码", **event))[0]
            )
            query.assert_not_called()
            p.legacy_groups["bot"] = {}
            try:
                self.assertTrue(
                    (await p.chronicle_command(text="崩三前瞻兑换码", **event))[0]
                )
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertTrue(
                    (await p.chronicle_command(text="#cdk-u EXAMPLE", **event))[0]
                )
                deliver.assert_not_awaited()
            finally:
                release.set()
            await asyncio.gather(*p.inbox_tasks.values())
            messages = [call.args[1] for call in deliver.await_args_list]
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0], "直播活动")
            self.assertIn("绑定UID", messages[1])

    async def test_uid_commands_keep_displayed_numbers_and_protect_credentials(self):
        from plugin import COMMANDS

        p = self.plugin
        target = Target.read(self.event)
        p.game.vault.save(target.owner, "gs", "123456789", "cn", "fixture=value")

        async def command(text):
            self.assertIsNotNone(re.fullmatch(COMMANDS["account"], text))
            with patch.object(p, "deliver", new=AsyncMock()) as send:
                handled, _, _ = await p.account_command(text=text, **self.event)
                self.assertTrue(handled)
                send.assert_not_awaited()
                await asyncio.gather(*p.inbox_tasks.values())
                send.assert_awaited_once()
                return send.await_args.args[1]

        for uid in ("100000002", "100000001"):
            self.assertEqual((await command("#绑定uid" + uid)).mode, "uidList")
        self.assertIn("请带上序号", await command("#删除uid"))
        self.assertEqual(await command("删除uid+1"), "CK对应UID无法直接删除，请通过【#删除ck】命令来删除")
        self.assertEqual(await command("#uid0"), "uid序号输入错误")
        self.assertEqual(await command("#解绑uid99"), "uid序号输入错误")
        gs = (await command("#UID3")).values["data"]["uids"][0]
        self.assertEqual(gs["uid"], "100000002")
        self.assertEqual([r["uid"] for r in gs["uidList"]], ["123456789", "100000001", "100000002"])
        gs = (await command("#解绑uid+3")).values["data"]["uids"][0]
        self.assertEqual(gs["uid"], "123456789")
        self.assertEqual([r["uid"] for r in gs["uidList"]], ["123456789", "100000001"])

    async def test_uid_followup_retries_and_returns_before_rendering(self):
        p = self.plugin
        target = Target.read(self.event)
        await p.account_command(text="星铁绑定uid", **self.event)
        self.assertEqual(p.game.pending[target.conversation].game, "sr")
        await asyncio.gather(*p.inbox_tasks.values())
        with patch.object(p, "deliver", new=AsyncMock()) as send:
            for value in ("编号无效", "100000002"):
                message = {**self.event["message"], "raw_message": [{"type": "text", "data": value}]}
                self.assertEqual(await p.followup(**{**self.event, "message": message}), {"action": "abort"})
            send.assert_not_awaited()
            self.assertNotIn(target.conversation, p.game.pending)
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_args_list[0].args[1], "星铁UID输入错误")
            self.assertEqual(send.await_args_list[1].args[1].values["data"]["uids"][1]["uid"], "100000002")

    async def test_linked_uid_requires_both_accounts_and_is_revocable(self):
        main = self.event
        child = {
            **main,
            "user_id": "654321",
            "message": {**main["message"], "user_info": {"user_id": "654321"}},
        }
        target = Target.read(main)
        self.plugin.game.store.bind(target.owner, "gs", "100000001")
        await self.plugin.account_command(text="#绑定主用户[12345]", **child)
        proof = self.ctx.send.text.await_args.args[0].splitlines()[-1]
        await self.plugin.account_command(text=proof, **child)
        self.assertIn("切换到主用户", self.ctx.send.text.await_args.args[0])
        await self.plugin.account_command(text=proof, **main)
        self.assertIn("绑定成功", self.ctx.send.text.await_args.args[0])
        async def child_uids():
            with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
                await self.plugin.account_command(text="#uid", **child)
                await asyncio.gather(*self.plugin.inbox_tasks.values())
                return deliver.await_args.args[1].values

        self.assertIn("100000001", str(await child_uids()))
        linked = self.plugin.linked_accounts
        for family, cmd in [
            ("admin", "用户统计"),
            ("account", "删除CK"),
            ("chronicle", "cdk-u abcd"),
            ("history", "导出记录"),
            ("profile", "删除面板数据"),
        ]:
            self.assertEqual(
                linked.for_query(Target.read(child), family, cmd), Target.read(child)
            )
        await self.plugin.account_command(text="#解绑主用户", **child)
        self.assertNotIn("100000001", str(await child_uids()))
        await self.plugin.account_command(text=proof, **main)
        self.assertIn("校验失败", self.ctx.send.text.await_args.args[0])

    async def test_tarot_two_sided_matches_stay_in_group(self):
        from maibot_yunzai_services import tarot

        p = self.plugin
        p.config.role_card = True
        uid = "100000001"
        p.game.store.bind(Target.read(self.event).owner, "gs", uid)
        a = {"name": "日", "is_unlock": True, "unlock_num": 3, "icon": ""}
        b = {"name": "月", "is_unlock": False, "unlock_num": 0, "icon": ""}
        album = {"curr_num": 1, "total_num": 2, "list": [a, b]}
        partner = {
            "curr_num": 1,
            "total_num": 2,
            "list": [
                {**a, "is_unlock": False, "unlock_num": 0},
                {**b, "is_unlock": True, "unlock_num": 2},
            ],
        }
        friend = Target("qq", "bot", "54321", "100", "", "")
        tarot.match(p.game.store, friend, "100000002", "旅行者", partner, False)
        provider = SimpleNamespace(
            get_imaginarium_theater=AsyncMock(return_value={"tarot_card_state": album})
        )
        with patch.object(p.game.vault, "client", return_value=provider):
            await p.chronicle_command(
                text="#月谕圣牌交换", **{**self.event, "group_id": "100"}
            )
            p.ctx.send.image.assert_awaited_once()
            await p.chronicle_command(
                text="#月谕圣牌交换", **{**self.event, "group_id": "200"}
            )
            self.assertIn("暂无可互相交换", p.ctx.send.text.await_args.args[0])
            await p.chronicle_command(text="#月谕圣牌交换", **self.event)
            self.assertIn("仅支持在群聊", p.ctx.send.text.await_args.args[0])

    async def test_birthday_and_archive_permissions(self):
        from maibot_yunzai_services import birthday, diary

        vault = self.plugin.game.vault
        target = Target.read(self.event)
        uid = "100000001"
        vault.save(target.owner, "gs", uid, "cn", "test=fixture")
        self.plugin.game.store.bind(target.owner, "gs", uid)
        with patch.object(
            birthday, "request", side_effect=[({}, "synthetic"), ({"role": []}, "")]
        ):
            await self.plugin.account_command(text="#留影叙佳期", **self.event)
        self.assertEqual(self.ctx.send.text.await_args.args[0], "今天没有生日角色哦~")
        from PIL import Image
        from io import BytesIO

        out = BytesIO()
        Image.new("RGB", (3, 3)).save(out, format="PNG")
        role = {
            "role_id": 42,
            "name": "刻晴",
            "take_picture": "https://upload-bbs.miyoushe.com/fixture.png",
        }
        with patch.object(birthday, "official_image", return_value=True), patch.object(
            birthday, "read_public", return_value=out.getvalue()
        ), patch.object(
            birthday,
            "request",
            side_effect=[({}, "synthetic"), ({"role": [role]}, ""), ({}, "")],
        ) as req:
            await self.plugin.account_command(text="领角色生日卡", **self.event)
            self.assertTrue("post_my_draw" in req.call_args.args[0])
            self.assertEqual(req.call_args.args[2], {"role_id": 42})
        self.assertEqual(self.ctx.send.image.await_count, 1)
        await self.plugin.account_command(text="#原石任务", **self.event)
        self.assertEqual(
            self.ctx.send.text.await_args.args[0], "只有主人可以使用此命令"
        )
        self.plugin.config.owners.append(target.user)
        foreign = Target("qq", "other", target.user, "", "", "")
        vault.save(foreign.owner, "gs", "100000002", "cn", "test=fixture")
        api = SimpleNamespace(
            default_game="gs",
            request_ledger=AsyncMock(
                return_value={
                    "month_data": {"current_primogems": 160, "current_mora": 30000}
                }
            ),
        )
        with patch.object(vault, "client", return_value=api):
            await self.plugin.account_command(text="#原石任务", **self.event)
            await asyncio.gather(*list(self.plugin.archive_jobs.values()))
            self.assertEqual(api.request_ledger.await_count, 3)
            self.assertTrue(
                all(c.args[0] == int(uid) for c in api.request_ledger.await_args_list)
            )
            self.assertIn("1/1", self.ctx.send.text.await_args.args[0])
            await diary.archive(vault, target.account, "gs")
            self.assertEqual(api.request_ledger.await_count, 4)

    async def test_record_help_queues_the_original_platform_image(self):
        from yunzai.media import asset_bytes

        for command, filename in (
            ("记录帮助", "记录帮助.png"),
            ("#pc帮助", "记录帮助-电脑.png"),
            ("ios帮助", "记录帮助-苹果.png"),
        ):
            with self.subTest(command=command):
                self.ctx.send.image.reset_mock()
                handled = await self.plugin.history_command(text=command, **self.event)
                self.assertEqual(handled, (True, None, 2))
                self.ctx.send.image.assert_not_awaited()
                await asyncio.gather(*self.plugin.inbox_tasks.values())
                self.ctx.send.image.assert_awaited_once()
                data = base64.b64decode(self.ctx.send.image.await_args.args[0])
                self.assertEqual(data, asset_bytes("logHelp/" + filename, genshin=True))

    async def test_status_and_strategy(self):
        from maibot_yunzai_services.strategy import select_image

        target = Target.read(self.event)
        self.plugin.status.record(target, "receive", ["text", "image"])
        handled, _, action = await self.plugin.admin_command(text="#统计", **self.event)
        self.assertTrue(handled)
        self.assertEqual(action, 2)
        self.ctx.send.text.assert_not_awaited()
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("总计 ------- 收 1 发 0", self.ctx.send.text.await_args.args[0])
        self.plugin.config.owners.append(target.user)
        await self.plugin.admin_command(text="#统计 消息 image", **self.event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        nodes = self.ctx.api.call.await_args.kwargs["params"]["messages"]
        self.assertEqual(len(nodes), 2)
        self.assertIn(
            "总计 ------- 收 1 发 0", nodes[0]["data"]["content"][0]["data"]["text"]
        )
        self.assertIn("插件加载用时", nodes[1]["data"]["content"][0]["data"]["text"])
        await self.plugin.admin_command(text="#统计 日期 123", **self.event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "日期格式错误：123")
        self.assertNotIn(
            "消息统计",
            self.ctx.api.call.await_args.kwargs["params"]["messages"][0]["data"]["content"][0]["data"]["text"],
        )
        self.assertEqual(
            select_image(
                "刻晴",
                1,
                [
                    {
                        "post": {"subject": "刻晴攻略"},
                        "image_list": [
                            {"url": "small", "size": "6"},
                            {"url": "large", "size": "20"},
                        ],
                    }
                ],
            ),
            "large",
        )
        await self.plugin.community_command(text="#攻略帮助", **self.event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("7——婧枫赛赛", self.ctx.send.text.await_args.args[0])

    async def test_explicit_abyss_uid_reaches_normal_handler_with_summary_disabled(self):
        text = "#深渊123456789"
        with (
            patch("plugin.chronicle", new=AsyncMock(return_value="合成战绩")) as fetch,
            patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver,
        ):
            self.assertEqual(await self.plugin.chronicle_command(text=text, **self.event), (True, None, 2))
            fetch.assert_not_awaited()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertEqual(fetch.await_args.args[2:4], ("gs", text[1:]))
            self.assertEqual(deliver.await_args.args[1], "合成战绩")

    async def test_player_headers_render_sender_picture_and_game_fallback(self):
        from time import time
        from io import BytesIO
        from PIL import Image
        from plugin import MiaoView
        from maibot_yunzai_services import rank_faces

        icon = "https://upload-bbs.mihoyo.com/fixture-face.png"
        target = Target("qq", "8", "12345", "77", "test", "", data_user="54321")
        with self.plugin.game.store.connection(True) as db:
            db.execute(
                "INSERT INTO linked_accounts(account,child,parent,expires) VALUES(?,?,?,?)",
                (target.account, target.user, target.data_user, int(time()) + 3600),
            )
        index = {
            "stats": {},
            "role": {"nickname": "合成角色", "game_head_icon": icon},
            "avatars": [],
            "world_explorations": [{"id": 99, "name": "暂无图标的新地区", "exploration_percentage": 400}],
        }
        color = (18, 244, 157)
        source = BytesIO()
        Image.new("RGB", (90, 90), color).save(source, "PNG")
        official = Path(self.tmp.name) / "official.png"
        official.write_bytes(source.getvalue())

        async def draw(mode):
            view = MiaoView(mode, {"uid": "123456789", "game": "gs", "user": target.user,
                                   "sender": "测试", "data": {"index": index}})
            await self.plugin.deliver(target, view)
            png = base64.b64decode(self.ctx.send.image.await_args.args[0])
            with Image.open(BytesIO(png)) as image:
                header = image.crop((0, 0, image.width, min(260, image.height))).convert("RGB")
                self.assertGreater(sum(px == color for px in header.getdata()), 100)
                if mode == "roleExplore":
                    body = image.crop((0, header.height, image.width, image.height)).convert("RGB")
                    self.assertNotIn(color, body.getdata())
            return view.values

        with patch.object(rank_faces, "_download", return_value=source.getvalue()) as download:
            for mode in ("roleCard", "roleExplore"):
                values = await draw(mode)
                self.assertEqual(values["avatarUrl"], rank_faces.FACE_URL + target.user)
                self.assertIn(values["avatarUrl"], values["newsImages"])
            download.assert_called_once()
        with (
            patch.object(rank_faces, "sender_face", return_value={}),
            patch("maibot_yunzai_services.news.pictures", new=AsyncMock(return_value={icon: str(official)})),
        ):
            self.assertEqual((await draw("roleExplore"))["avatarUrl"], icon)

    async def test_theater_eligible_characters_forward(self):
        from maibot_yunzai_services import theater
        from maibot_yunzai_services.transport import Target

        self.plugin.config.profile_stat = True
        uid = "100000001"
        owner = Target.read(self.event).owner
        game = self.plugin.game
        game.store.bind(owner, "gs", uid)
        game.store.save_avatars(
            "gs", uid, {"10000042": {"id": 10000042, "name": "刻晴", "level": 75}}
        )
        rules = {
            "initial": [10000003],
            "invite": [10000042],
            "elements": ["anemo"],
            "bosses": ["第三幕：测试"],
        }
        source_setting = "#喵喵设置幻想数据库2"
        with patch.object(self.plugin, "deliver", new=AsyncMock()):
            await self.plugin.admin_command(text=source_setting, **self.event)
            self.assertEqual(game.theater_source(), 4)
            self.plugin.config.owners.append(self.event["user_id"])
            await self.plugin.admin_command(text=source_setting, **self.event)
            self.assertEqual(game.theater_source(), 2)
        with patch.object(theater, "season", return_value=rules) as fetch:
            await self.plugin.profile_command(text="#202407幻想角色列表", **self.event)
            fetch.assert_not_called()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            fetch.assert_called_once_with(game.store.path.parent / "theater", "202407", 2)
        call = self.ctx.api.call.await_args
        nodes = call.kwargs["params"]["messages"]
        self.assertIn("开幕角色：琴", nodes[0]["data"]["content"][0]["data"]["text"])
        self.assertTrue(
            nodes[1]["data"]["content"][0]["data"]["file"].startswith("base64://iVBOR")
        )
        with self.assertRaises(ValueError):
            theater.season(Path(self.tmp.name), "202413")

    async def test_payment_link_and_report(self):
        from maibot_yunzai_services import gacha_link, payments
        from maibot_yunzai_services.transport import Target

        link = "https://user.mihoyo.com/player-log?auth_appid=csc&authkey=synthetic"
        with self.assertRaises(ValueError):
            gacha_link.parse_link(link)
        for wrong in (
            "https://evil.invalid/player-log?authkey=synthetic",
            "https://webstatic.mihoyo.com/gacha?authkey=synthetic",
        ):
            with self.assertRaises(ValueError):
                payments.key_from(wrong)

        def row(i, amount, month):
            return {
                "id": str(i),
                "add_num": str(amount),
                "datetime": f"2026-{month:02}-01 10:00:00",
            }

        def service(method, key, cursor=""):
            if method == "GetUserInfo":
                return {"uid": "100000001"}
            if method == "GetPrimogemLog":
                return {"list": [row(2, 680, 10), row(1, 160, 10)]}
            return {
                "list": (
                    [row(i, 60, 11) for i in range(40, 20, -1)]
                    if not cursor
                    else [row(20, 300, 10)]
                )
            }

        event = {
            **self.event,
            "message": {
                **self.event["message"],
                "raw_message": [{"type": "text", "data": {"text": link}}],
            },
        }
        owner = Target.read(event).owner
        with patch.object(payments, "read", side_effect=service) as read:
            self.assertEqual(
                await self.plugin.followup(**{**event, "group_id": "100"}),
                {"action": "abort"},
            )
            read.assert_not_called()
            self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
            await asyncio.gather(*list(self.plugin.pay_jobs.values()))
            self.assertEqual(read.call_count, 4)
        self.ctx.send.image.assert_awaited_once()
        cached = self.plugin.payments.cached(owner, "100000001")
        self.assertEqual(cached.values["data"]["topData"][0]["value"], "￥218")
        self.assertEqual(cached.values["data"]["topData"][1]["value"], 1500)
        self.assertIsNone(self.plugin.payments.cached("other", "100000001"))
        result = await self.plugin.history_command(text="消费记录", **self.event)
        self.assertEqual(result, (True, None, 2))
        self.assertEqual(self.ctx.send.image.await_count, 1)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.image.await_count, 2)
        with patch.object(
            payments,
            "read",
            side_effect=[{"uid": "100000001"}, {"list": []}, ValueError("失败")],
        ):
            with self.assertRaises(ValueError):
                await self.plugin.payments.refresh(owner, "other")
        self.assertEqual(
            self.plugin.payments.cached(owner, "100000001").values, cached.values
        )

    async def test_slow_help_releases_hook_and_preserves_chat_order(self):
        p = self.plugin
        p.config.generic_help = True
        gate = asyncio.Event()
        started = asyncio.Event()
        delivered = []

        async def slow_send(target, view, source_id):
            if source_id == "one":
                started.set()
                await gate.wait()
            delivered.append(source_id)

        def event(mid, user):
            return {
                **self.event, "user_id": user,
                "message": {**self.event["message"], "message_id": mid,
                            "raw_message": [{"type": "text", "data": "#菜单"}]},
            }

        with patch.object(p, "deliver", side_effect=slow_send):
            self.assertEqual(await p.generic_help_hook(**event("one", "1")), {"action": "abort"})
            await asyncio.wait_for(started.wait(), timeout=2)
            self.assertEqual(await p.generic_help_hook(**event("two", "1")), {"action": "abort"})
            await p.generic_help_hook(**event("other", "2"))
            await asyncio.sleep(0)
            self.assertEqual(delivered, ["other"])
            gate.set()
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(delivered, ["other", "one", "two"])
            self.assertFalse(p.inbox_tasks)

    async def test_unload_cancels_running_and_queued_replies(self):
        p = self.plugin
        p.config.generic_help = True
        started = asyncio.Event()
        cancelled = asyncio.Event()
        calls = []

        async def wait_reply(target, result, source_id):
            calls.append(source_id)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(p, "deliver", side_effect=wait_reply):
            for mid in ("running", "waiting"):
                message = {
                    **self.event["message"], "message_id": mid,
                    "raw_message": [{"type": "text", "data": "#菜单"}],
                }
                self.assertEqual(
                    await p.generic_help_hook(**{**self.event, "message": message}),
                    {"action": "abort"},
                )
            await asyncio.wait_for(started.wait(), timeout=2)
            await p.on_unload()
            self.assertTrue(cancelled.is_set())
            self.assertEqual(calls, ["running"])
            self.assertFalse(p.inbox_tasks)
            self.assertFalse(p.inboxes)

    async def test_import_session(self):
        (Path(self.tmp.name) / "file.json").write_bytes(sample())
        await self.plugin.history_command(text="#导入记录", **self.event)
        raw = {"type": "file", "data": {"file_id": "file:1", "name": "gacha.json"}}
        event = {
            **self.event,
            "message": {
                **self.event["message"], "is_notify": True,
                "additional_config": {"napcat_notice_type": "offline_file"},
                "raw_message": [{"type": "text", "data": "收到文件"}, raw],
            },
        }
        self.assertEqual(
            await self.plugin.followup(**{**event, "user_id": "54321"}),
            {"action": "continue"},
        )
        self.assertEqual(
            await self.plugin.followup(**{**event, "group_id": "other"}),
            {"action": "continue"},
        )
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            self.ctx.send.text.await_args.args[0],
            "gacha.json，原神记录导入成功\n"
            f"常驻记录：{GACHA_SAMPLE_COUNTS['200']}条\n"
            f"角色记录：{GACHA_SAMPLE_COUNTS['301']}条\n"
            f"武器记录：{GACHA_SAMPLE_COUNTS['302']}条\n"
            f"集录记录：{GACHA_SAMPLE_COUNTS['500']}条",
        )
        self.assertEqual(self.ctx.api.call.await_count, 1)
        row = {
            "id": "801",
            "item_id": "1005",
            "gacha_type": "11",
            "time": "2025-01-02 03:04:05",
        }
        (Path(self.tmp.name) / "file.json").write_text(
            json.dumps(
                {
                    "hk4e": [{"uid": "100000004", "list": [{**row, "gacha_type": "301"}]}],
                    "hkrpg": [{"uid": "100000004", "list": [row]}],
                }
            ),
            encoding="utf-8",
        )
        await self.plugin.history_command(text="#星铁导入记录", **self.event)
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("星铁记录导入成功", self.ctx.send.text.await_args.args[0])
        self.assertNotIn("原神记录导入成功", self.ctx.send.text.await_args.args[0])
        await self.plugin.history_command(text="#导入记录", **self.event)
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        message = self.ctx.send.text.await_args.args[0]
        self.assertIn("gacha.json，原神记录导入成功\n角色记录：1条", message)
        self.assertIn("gacha.json，星铁记录导入成功\n角色记录：1条", message)
        with patch("plugin.send_export", new=AsyncMock()) as send_export:
            self.assertTrue(
                (await self.plugin.history_command(text="#星铁导出记录v2", **self.event))[0]
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            send_export.assert_awaited_once()
            exported_uid, exported = send_export.await_args.args[-2:]
            self.assertEqual(exported_uid, "100000004")
            self.assertEqual(exported["info"]["srgf_version"], "v1.0")
            self.assertEqual(exported["list"][0]["id"], "801")

    async def test_group_archive_prompt_upload_and_recall_order(self):
        plugin = self.plugin
        event = {**self.event, "group_id": "100"}
        target = Target.read(event)
        outputs = []

        async def send_text(text, stream):
            outputs.append(text)
            return True

        async def action(method, **kwargs):
            parts = kwargs["params"]["message"]
            self.assertEqual(parts[0], {"type": "at", "data": {"qq": target.user}})
            outputs.append(parts[1]["data"]["text"].strip())
            return {"retcode": 0, "data": {}}

        self.ctx.send.text.side_effect = send_text
        self.ctx.api.call.side_effect = action
        for query, expected in [
            ("#导入记录", "#强制导入记录"), ("星铁导入记录json", "*强制导入记录"),
            ("*导出记录v2", "*强制导出记录"),
        ]:
            self.assertEqual(await plugin.history_command(text=query, **event), (True, None, 2))
            self.assertNotIn(target.conversation, plugin.game.pending)
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertIn(f"【{expected}】", outputs[-1])

        outputs.clear()
        await plugin.history_command(text="*强制导入记录", **event)
        self.assertEqual(plugin.game.pending[target.conversation].game, "sr")
        await asyncio.gather(*plugin.inbox_tasks.values())
        outputs.clear()
        self.assertEqual(await plugin.history_command(text="#强制导入记录", **event), (True, None, 2))
        self.assertEqual(outputs, [])
        self.assertIn(target.conversation, plugin.game.pending)
        file_msg = {**event["message"], "raw_message": [
            {"type": "file", "data": {"name": "example.json", "file_id": "fixture"}}
        ]}
        with patch("plugin.attachment", new=AsyncMock(return_value=b"{")) as read:
            self.assertEqual(await plugin.followup(**{**event, "message": file_msg}), {"action": "abort"})
            read.assert_not_awaited()
            await asyncio.gather(*plugin.inbox_tasks.values())
        self.assertEqual(outputs, ["请发送Json文件", "example.json,json格式错误", "已收到文件，请撤回"])
        self.assertNotIn(target.conversation, plugin.game.pending)

    async def test_archive_export_falls_back_and_sends_notice_before_upload(self):
        uid, empty_uid = "600000001", "600000002"
        target = Target.read(self.event)
        row = {
            "id": "2025032608000000001",
            "item_id": "1001",
            "gacha_type": "11",
            "time": "2025-03-26 08:00:00",
        }
        store = self.plugin.game.store
        store.import_record_file(
            target.owner, json.dumps({"hkrpg": [{"uid": uid, "list": [row]}]}).encode()
        )
        store.bind(target.owner, "sr", empty_uid)

        async def send_text(text, stream):
            outputs.append(("notice", text))
            return True

        async def action(method, *, params):
            outputs.append(("upload", method, params))
            return {"retcode": 0, "data": {}}

        self.ctx.send.text.side_effect = send_text
        self.ctx.api.call.side_effect = action
        for group, command, action_name, key in (
            ("", "*导出记录", "upload_private_file", "user_id"),
            ("100", "*强制导出记录", "upload_group_file", "group_id"),
        ):
            with self.subTest(group=group):
                outputs = []
                event = {**self.event, "group_id": group}
                self.assertTrue((await self.plugin.history_command(text=command, **event))[0])
                await asyncio.gather(*self.plugin.inbox_tasks.values())
                notice, upload = outputs
                self.assertEqual(notice, ("notice", f"导出成功：{uid}.json，共1条 \n请接收文件"))
                self.assertTrue(upload[1].endswith(action_name))
                self.assertEqual(upload[2][key], int(group or target.user))
                self.assertEqual(upload[2]["name"], f"{uid}.json")
                data = json.loads(base64.b64decode(upload[2]["file"].removeprefix("base64://")))
                self.assertEqual(data["hkrpg"][0]["uid"], uid)
                self.assertEqual(store.bindings(target.owner, "sr")[0], empty_uid)

    async def test_mixed_archive_retry_reports_each_game_without_duplicate_rows(self):
        target = Target.read(self.event)
        gs_uid, sr_uid = "600000001", "800000001"
        row = {
            "id": "2025032608000000001",
            "item_id": "1001",
            "time": "2025-03-26 08:00:00",
        }
        payload = {
            "hk4e": [{"uid": gs_uid, "list": [{**row, "gacha_type": "301"}]}],
            "hkrpg": [{"uid": sr_uid, "list": [{**row, "gacha_type": "11"}]}],
        }
        valid = json.dumps(payload).encode()
        store = self.plugin.game.store
        file_message = {
            **self.event["message"],
            "raw_message": [
                {"type": "file", "data": {"name": "mixed.json", "file_id": "synthetic"}}
            ],
        }
        with patch("plugin.attachment", new=AsyncMock(side_effect=[b"{", valid, valid])):
            for expected in (
                "mixed.json,json格式错误",
                "mixed.json，原神记录导入成功\n角色记录：1条\nmixed.json，星铁记录导入成功\n角色记录：1条",
            ):
                repeats = 1 if "格式错误" in expected else 2
                for _ in range(repeats):
                    await self.plugin.history_command(text="#导入记录", **self.event)
                    result = await self.plugin.followup(**{**self.event, "message": file_message})
                    self.assertEqual(result, {"action": "abort"})
                    self.assertEqual(
                        await self.plugin.followup(**{**self.event, "message": file_message}),
                        {"action": "continue"},
                    )
                    await asyncio.gather(*self.plugin.inbox_tasks.values())
                    self.assertEqual(self.ctx.send.text.await_args.args[0], expected)
        self.assertEqual(len(store.records(target.owner, "gs", gs_uid)), 1)
        self.assertEqual(len(store.records(target.owner, "sr", sr_uid)), 1)

    async def test_file_timeout_replies_to_the_latest_unanswered_import(self):
        plugin = self.plugin
        event = {**self.event, "message": {**self.event["message"], "message_id": "one"}}
        loop = asyncio.get_running_loop()
        with patch.object(loop, "call_later", side_effect=lambda *_: MagicMock()) as schedule:
            await plugin.history_command(text="#导入记录", **event)
            key = Target.read(event).conversation
            old_timer = plugin.file_timeouts[key]
            self.assertAlmostEqual(schedule.call_args.args[0], 120, delta=1)
            event["message"] = {**event["message"], "message_id": "two"}
            await plugin.history_command(text="#导入记录", **event)
            old_timer.cancel.assert_called_once()
            expire = schedule.call_args.args[1]
        with patch.object(plugin.chat_tools, "send_parts", new=AsyncMock()) as reply:
            expire()
            await asyncio.gather(*plugin.inbox_tasks.values())
            reply.assert_awaited_once()
            self.assertEqual(reply.await_args.args[-1], [
                {"type": "reply", "data": {"id": "two"}},
                {"type": "text", "data": {"text": "操作超时已取消"}},
            ])
            self.assertNotIn(key, plugin.file_timeouts)
            self.assertNotIn(key, plugin.game.pending)

    async def test_archive_link_consumed_once_in_requesting_conversation(self):
        plugin = self.plugin
        link = "https://archive.example.test/shared.json"
        message = {**self.event["message"], "raw_message": [{"type": "text", "data": link}]}
        with patch("plugin.record_file_link.read_file_link", return_value=sample()) as read:
            await plugin.history_command(text="#导入记录", **self.event)
            other = {**self.event, "user_id": "54321", "message": message}
            self.assertEqual(await plugin.followup(**other), {"action": "continue"})
            event = {**self.event, "message": message}
            self.assertEqual(await plugin.followup(**event), {"action": "abort"})
            self.assertEqual(await plugin.followup(**event), {"action": "continue"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            read.assert_called_once_with(link)
            self.assertIn("shared.json，原神记录导入成功", self.ctx.send.text.await_args.args[0])
            self.assertEqual(self.ctx.send.text.await_count, 2)
        self.ctx.send.text.reset_mock()
        with patch("plugin.send_export", new=AsyncMock()) as upload:
            self.assertEqual(await plugin.history_command(text="#导出记录", **self.event), (True, None, 2))
            upload.assert_not_awaited()
            await asyncio.gather(*plugin.inbox_tasks.values())
            upload.assert_awaited_once()
            uid, payload = upload.await_args.args[-2:]
            self.assertIn(
                f"{uid}.json，共{GACHA_SAMPLE_TOTAL}条",
                self.ctx.send.text.await_args.args[0],
            )
            self.assertEqual(len(payload["hk4e"][0]["list"]), GACHA_SAMPLE_TOTAL)

    async def test_private_limit_applies_only_to_owned_commands_and_pending_files(self):
        import time

        plugin = self.plugin
        plugin.config.disable_private = True
        plugin.config.disable_private_message = "仅允许记录与凭据"
        plugin.config.disable_private_allow = ["stoken", r"^#刻晴面板$"]
        target = Target.read(self.event)
        plugin.game.expect(target, "file", "gs")
        self.assertTrue(plugin.private_text_allowed("#记录帮助"))
        self.assertTrue(plugin.private_text_allowed("#我的UID2"))
        self.assertTrue(plugin.private_text_allowed("_MHYUUID=sample"))
        self.assertTrue(plugin.private_text_allowed("stoken=sample"))
        self.assertTrue(plugin.private_text_allowed("#星铁导出记录v2"))
        self.assertTrue(plugin.private_text_allowed("#删除ck"))

        def message(segment):
            return {
                **self.event,
                "message": {**self.event["message"], "raw_message": [segment]},
            }

        with (
            patch.object(plugin, "deliver", new=AsyncMock()) as deliver,
            patch.object(plugin.game, "profile", new=AsyncMock(return_value="面板")),
            patch.object(plugin, "_finish_input", new=AsyncMock()) as finish,
            patch("plugin.time", wraps=time) as clock,
        ):
            clock.monotonic.return_value = 100.0
            self.assertEqual(
                await plugin.followup(**message({"type": "text", "data": "你好"})),
                {"action": "continue"},
            )
            self.assertTrue((await plugin.profile_command(text="#甘雨面板", **self.event))[0])
            self.assertTrue((await plugin.profile_command(text="#甘雨面板", **self.event))[0])
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertEqual(deliver.await_count, 1)
            self.assertEqual(deliver.await_args.args[-1], "仅允许记录与凭据")
            clock.monotonic.return_value = 110.1
            plugin.game.expect(target, "file", "gs")
            for filename, action in (
                ("record.zip", "abort"),
                ("log.txt", "abort"),
                ("log.xlsx", "abort"),
                ("record.JSON", "abort"),
            ):
                plugin.game.expect(target, "file", "gs")
                event = message({"type": "file", "data": {"name": filename}})
                event["message"]["is_notify"] = True
                event["message"]["additional_config"] = {
                    "napcat_notice_type": "offline_file"
                }
                self.assertEqual(await plugin.followup(**event), {"action": action})
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertEqual(finish.await_count, 3)
            self.assertEqual(finish.await_args.args[2]["name"], "record.JSON")
            self.assertEqual(deliver.await_count, 2)

            poke = {
                **self.event,
                "message": {
                    **self.event["message"],
                    "is_notify": True,
                    "additional_config": {
                        "napcat_notice_type": "notify",
                        "napcat_notice_sub_type": "poke",
                        "napcat_notice_payload": {"target_id": target.account},
                    },
                },
            }
            self.assertEqual(await plugin.followup(**poke), {"action": "abort"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertEqual(deliver.await_count, 3)

            self.assertTrue((await plugin.profile_command(text="#刻晴面板", **self.event))[0])
            plugin.config.owners = [target.user]
            self.assertTrue((await plugin.profile_command(text="#甘雨面板", **self.event))[0])
            plugin.config.private_enabled = False
            self.assertFalse((await plugin.profile_command(text="#甘雨面板", **self.event))[0])
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertEqual(
                [call.args[1] for call in deliver.await_args_list[-2:]],
                ["面板", "面板"],
            )

            upload = message({"type": "file", "data": {"name": "group.json"}})
            finish.reset_mock()
            upload["group_id"] = "100"
            upload["message"]["is_notify"] = True
            upload["message"]["additional_config"] = {
                "napcat_notice_type": "group_upload"
            }
            plugin.game.expect(Target.read(upload), "file", "gs")
            self.assertEqual(await plugin.followup(**upload), {"action": "abort"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            finish.assert_awaited_once()
            self.assertEqual(finish.await_args.args[2]["name"], "group.json")

    async def test_keyword_flow(self):
        async def receive(text, group="100", user="12345"):
            event = {
                **self.event,
                "group_id": group,
                "user_id": user,
                "message": {
                    **self.event["message"],
                    "message_id": "10",
                    "raw_message": [{"type": "text", "data": text}],
                },
            }
            return await self.plugin.followup(**event)

        self.ctx.api.call.return_value = {"retcode": 0, "data": {"message_id": 41}}
        self.assertEqual(await receive("#添加暗号"), {"action": "abort"})
        self.assertEqual(await receive("不串群", "200"), {"action": "continue"})
        await receive("第一句")
        await receive("#结束添加")
        self.assertEqual(await receive("暗号", "200"), {"action": "continue"})
        self.assertEqual(await receive("暗号", "100", "54321"), {"action": "abort"})
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        msg = self.ctx.api.call.await_args.kwargs["params"]["message"]
        self.assertEqual(msg[-1], {"type": "text", "data": {"text": "第一句"}})
        await receive("#全局添加全群")
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("只有主人", self.ctx.send.text.await_args.args[0])
        await receive("#删除暗号")
        self.assertEqual(await receive("暗号"), {"action": "continue"})
        await self.plugin.chat_tools.close()

    async def test_incomplete_showcase_refreshes_once_and_preserves_saved_builds(self):
        game = self.plugin.game
        target = Target.read(self.event)
        uid = "100000001"
        row = json.loads((FIX / "keqing.json").read_bytes())
        char_id = str(row["id"])
        game.store.save_avatars("gs", uid, {char_id: {"id": row["id"], "level": 30}})
        with patch(
            "maibot_yunzai_services.game.fetch_showcase",
            return_value=({char_id: row}, 60, {}),
        ) as fetch:
            views = await asyncio.gather(
                *(game.profile(target, "gs", "刻晴详情" + uid) for _ in range(2))
            )
            self.assertEqual([v.mode for v in views], ["profile", "profile"])
            self.assertIn("冷却", await game.profile(target, "gs", "更新刻晴老婆面板" + uid))
            self.assertIn("冷却", await game.profile(target, "gs", "更新面板" + uid))
            self.assertIn("暂无", await game.profile(target, "gs", "甘雨详情" + uid))
            fetch.assert_called_once_with("gs", uid, "0")
        self.assertEqual(game.store.avatars("gs", uid)[char_id], row)

    async def test_refresh_rank_reads_live_members_and_account_scoped_uids(self):
        p = self.plugin
        game = p.game
        group = "100"
        target = Target.read({**self.event, "group_id": group})
        p.config.owners = [target.user]
        ids = ["100000211", "100000212", "100000213", "100000214"]
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        for uid in ids:
            game.store.save_avatars("gs", uid, {str(avatar["id"]): avatar})
        game.store.bind(target.owner, "gs", ids[0])
        seen = Target("qq", target.account, "12346", "", "", "")
        p.community.rankings.record_uid_owner(seen, ids[1])
        outsider = Target("qq", target.account, "12347", "", "", "")
        game.store.bind(outsider.owner, "gs", ids[2])
        other_bot = Target("qq", "other", target.user, "", "", "")
        game.store.bind(other_bot.owner, "gs", ids[3])
        for invalid in ("关闭刻晴排行", "更新刻晴排名"):
            self.assertIsNone(await p.community.rankings.query(game, target, "gs", invalid, True, True))
        with game.store.connection() as db:
            self.assertIsNone(db.execute("SELECT enabled FROM rank_groups WHERE grp=?", (group,)).fetchone())
        event = {**self.event, "group_id": group, "text": "#刷新群排名"}
        with patch.object(p, "deliver", new=AsyncMock()) as send:
            self.ctx.api.call.return_value = [{"user_id": target.user}, {"user_id": "12346"}]
            self.assertTrue((await p.dispatch("community", event))[0])
            self.ctx.api.call.assert_not_awaited()
            send.assert_not_awaited()
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_count, 2)
            self.assertIn("共刷新2个UID", send.await_args.args[1])
            self.ctx.api.call.assert_awaited_once()
            rows = p.community.rankings.members((target.account, group), "gs")
            self.assertEqual({row[0] for row in rows}, set(ids[:2]))
            self.ctx.api.call.return_value = None
            await p.dispatch("community", event)
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertIn("未能获取群成员", send.await_args.args[1])
            self.assertEqual(p.community.rankings.members((target.account, group), "gs"), rows)
            p.config.owners = []
            self.ctx.api.call.reset_mock()
            self.ctx.api.call.return_value = {"role": "member"}
            await p.dispatch("community", event)
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_args.args[1], "只有主人及群管理员可刷新排名...")
            self.ctx.api.call.assert_awaited_once()
            await p.dispatch("community", {**event, "text": "#重置未知角色排行"})
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_args.args[1], "只有管理员可重置排名")

    async def test_slow_rank_refresh_preserves_chat_order_and_releases_other_chats(self):
        plugin = self.plugin
        plugin.config.owners = [self.event["user_id"]]
        started = asyncio.Event()
        allow_members = asyncio.Event()
        other_replied = asyncio.Event()
        replies = []

        async def members(*args, **kwargs):
            started.set()
            await allow_members.wait()
            return [{"user_id": self.event["user_id"]}]

        async def deliver(target, result, *args):
            replies.append((target.group, result))
            if target.group == "200":
                other_replied.set()

        async def send(group, text):
            return await plugin.community_command(**{**self.event, "group_id": group, "text": text})

        with patch.object(plugin, "deliver", side_effect=deliver):
            self.ctx.api.call.side_effect = members
            self.assertFalse((await send("100", "#明天天气排行"))[0])
            self.assertEqual(await send("100", "#刷新群排行"), (True, None, 2))
            self.ctx.api.call.assert_not_awaited()
            await asyncio.wait_for(started.wait(), 2)
            try:
                self.assertEqual(await send("100", "#关闭群排行"), (True, None, 2))
                self.assertEqual(await send("200", "#关闭群排行"), (True, None, 2))
                await asyncio.wait_for(other_replied.wait(), 2)
                self.assertEqual([group for group, _ in replies], ["100", "200"])
            finally:
                allow_members.set()
                await asyncio.gather(*plugin.inbox_tasks.values())
        local = [message for group, message in replies if group == "100"]
        self.assertEqual(len(local), 3)
        self.assertIn("刷新中", local[0])
        self.assertIn("共刷新0个UID", local[1])
        self.assertIn("禁用", local[2])

    async def test_global_rank_switch_applies_to_queries_only(self):
        target = Target.read({**self.event, "group_id": "100"})
        self.plugin.admin.overrides["group_rank"] = False
        self.plugin.config.owners = [target.user]
        for command, expected in [
            ("#关闭群排名", "禁用"),
            ("#最牛刻晴", "群面板排名功能已禁用"),
            ("#刻晴评分排行", "群面板排名功能已禁用"),
            ("#启用群排名", "启用"),
        ]:
            with self.subTest(command=command):
                handled = await self.plugin.dispatch(
                    "community", {**self.event, "group_id": "100", "text": command}
                )
                self.assertTrue(handled[0])
                await asyncio.gather(*self.plugin.inbox_tasks.values())
                self.assertIn(expected, self.ctx.send.text.await_args.args[0])

    async def test_profile_options_only_gate_their_original_handlers(self):
        self.plugin.admin.overrides.update(
            avatar_profile=False, profile_change=False, char_talent=False,
        )

        async def send(command):
            outcome = await self.plugin.profile_command(**self.event, text="#" + command)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            return outcome

        for command in ("刻晴详情", "刻晴武器2", "刻晴命之座"):
            with self.subTest(command=command):
                self.assertFalse((await send(command))[0])
        self.ctx.send.text.assert_not_awaited()
        self.assertTrue((await send("刻晴面板换零命"))[0])
        self.assertEqual(self.ctx.send.text.await_args.args[0], "面板替换功能已禁用...")
        self.assertTrue((await send("更换面板帮助"))[0])
        self.ctx.send.image.assert_awaited_once()
        with patch(
            "maibot_yunzai_services.game.fetch_showcase", return_value=({}, 60, {})
        ) as fetch:
            self.assertTrue((await send("重载面板100000001"))[0])
            self.assertIn("本地暂无 UID 100000001", self.ctx.send.text.await_args.args[0])
            fetch.assert_called_once_with("gs", "100000001", "0")
        self.assertTrue((await send("刷新角色天赋"))[0])

    async def test_unreleased_wiki_setting_gates_data_before_fetch(self):
        plugin = self.plugin
        game = plugin.game
        released = await game.calc("lookup", name="刻晴", game="gs")
        self.assertIs(released["isRelease"], True)

        async def query(command):
            self.assertTrue((await plugin.profile_command(text="#" + command, **self.event))[0])
            await asyncio.gather(*plugin.inbox_tasks.values())
            return deliver.await_args.args[1]

        with (
            patch.object(plugin, "deliver", new=AsyncMock()) as deliver,
            patch.object(game, "calc", new=AsyncMock(return_value={**released, "isRelease": False})),
            patch("maibot_yunzai_services.game.abyss_stats.wiki_stats", new=AsyncMock(return_value={})) as stats,
            patch("maibot_yunzai_services.game.strategy.material", new=AsyncMock(return_value=b"guide")) as guide,
        ):
            for command in ("刻晴图鉴", "刻晴命座", "刻晴材料", "刻晴突破"):
                self.assertEqual(await query(command), "未实装角色资料已禁用...")
            stats.assert_not_awaited()
            guide.assert_not_awaited()

            plugin.admin.command(plugin.config, "喵喵设置未实装开启", True)
            self.assertEqual((await query("刻晴图鉴")).mode, "wiki")
            self.assertEqual((await query("刻晴命座")).mode, "cons")
            self.assertEqual(await query("刻晴突破"), b"guide")
            stats.assert_awaited_once()
            guide.assert_awaited_once()

    async def test_profile_list_refreshes_missing_or_invalid_showcases(self):
        game = self.plugin.game
        target = Target.read(self.event)
        row = json.loads((FIX / "keqing.json").read_bytes())
        char_id = str(row["id"])
        remote = {char_id: {**row, "_source": "enka", "_time": 1743465600000}}
        for uid, command, saved in (
            ("100000001", "面板", {}),
            (
                "100000002",
                "重载面板",
                {"10000022": {"id": 10000022, "level": 90, "_time": 1743552000000}},
            ),
        ):
            with self.subTest(command=command):
                if saved:
                    game.store.save_avatars("gs", uid, saved)
                with (
                    patch(
                        "maibot_yunzai_services.game.fetch_showcase",
                        return_value=(remote, 60, {}),
                    ) as fetch,
                    patch(
                        "maibot_yunzai_services.game.time.time_ns",
                        return_value=1743469200000 * 1_000_000,
                    ),
                ):
                    view = await game.profile(target, "gs", command + uid)
                    self.assertEqual(view.mode, "list")
                    self.assertEqual(set(view.values["avatars"]), {char_id})
                    self.assertEqual(view.values["updated"], [])
                    self.assertEqual(
                        view.values["updateTime"], {"profile": "04-01 09:00"}
                    )
                    self.assertEqual(view.values["source"], "Enka.Network")
                    cached = await game.profile(target, "gs", "重载面板" + uid)
                    self.assertEqual(cached.values["updated"], [])
                    self.assertEqual(cached.values["updateTime"], view.values["updateTime"])
                    self.assertIn("冷却", await game.profile(target, "gs", "更新面板" + uid))
                    fetch.assert_called_once_with("gs", uid, "0")
                if saved:
                    self.assertIn("10000022", game.store.avatars("gs", uid))
                with game.store.connection() as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT qq FROM rank_uid_owners WHERE account=? AND uid=?",
                            (target.account, uid),
                        ).fetchone(),
                        (target.user,),
                    )

    async def test_profile_list_uses_saved_source_and_omits_missing_time(self):
        game = self.plugin.game
        target = Target.read(self.event)
        uid = "100000001"
        row = json.loads((FIX / "keqing.json").read_bytes())
        char_id = str(row["id"])
        game.store.save_avatars("gs", uid, {char_id: row})
        with patch("maibot_yunzai_services.game.fetch_showcase") as fetch:
            cached = await game.profile(target, "gs", "面板" + uid)
            self.assertEqual(cached.values["source"], "外部导入")
            self.assertEqual(cached.values["updateTime"], {})
            fetch.assert_not_called()

    async def test_mys_panel_and_talent_refresh_keep_separate_player_times(self):
        game = self.plugin.game
        target = Target.read(self.event)
        uid = "100000001"
        row = json.loads((FIX / "keqing.json").read_bytes())
        rows = {str(row["id"]): {**row, "_source": "mysPanel"}}
        with game.store.connection(True) as db:
            db.execute(
                "INSERT INTO player_profile_times VALUES(?,?,?,?)",
                ("gs", uid, 1743465600000, 1743379200000),
            )
        with (
            patch.object(game.vault, "client"),
            patch.object(game, "mys_avatars", new=AsyncMock(return_value=rows)),
            patch(
                "maibot_yunzai_services.game.time.time_ns",
                return_value=1743469200000 * 1_000_000,
            ) as clock,
        ):
            game.vault.client.return_value.request_calculator = AsyncMock(
                return_value={
                    "skill_list": [
                        {"id": skill, "max_level": 10, "level_current": 8}
                        for skill in (1, 2, 3)
                    ]
                }
            )
            view = await game.profile(target, "gs", "米游社更新面板" + uid)
            self.assertEqual(view.values["source"], "米游社")
            self.assertEqual(
                view.values["updateTime"],
                {"profile": "04-01 09:00", "mys": "03-31 08:00"},
            )
            clock.return_value += 3600 * 1_000_000_000
            self.assertIn("天赋更新成功", await game.profile(target, "gs", "刷新天赋" + uid))
        self.assertEqual(
            game.store.player_profile_times("gs", uid),
            {"profile": 1743469200000, "mys": 1743379200000},
        )
        with patch.object(game.vault, "uids", return_value=[uid]):
            self.assertIn("已删除", await game.profile(target, "gs", "删除面板" + uid))
        self.assertEqual(game.store.player_profile_times("gs", uid), {})

    async def test_transformed_profile_does_not_overwrite_saved_build(self):
        uid = "100000001"
        row = json.loads((FIX / "keqing.json").read_bytes())
        self.plugin.game.store.save_avatars("gs", uid, {str(row["id"]): row})
        target = Target.read(self.event)
        self.plugin.game.store.bind(target.owner, "gs", uid)
        view = await self.plugin.game.profile(target, "gs", "刻晴面板换零命换精5雾切")
        self.assertEqual(view.values["avatar"]["cons"], 0)
        self.assertEqual(view.values["avatar"]["weapon"]["affix"], 5)
        self.assertEqual(self.plugin.game.store.avatars("gs", uid)[str(row["id"])], row)

    async def test_rank_cache_and_group_isolation(self):
        game = self.plugin.game
        target = Target.read({**self.event, "group_id": "100"})
        uid = "100000101"
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        game.store.save_avatars("gs", uid, {str(avatar["id"]): avatar})
        ranks = game.community.rankings
        ranks.observe(target, "gs", uid, [avatar["id"]])

        async def query(target, cmd):
            return await ranks.query(game, target, "gs", cmd, False, False)

        view = await query(target, "刻晴评分排行")
        self.assertEqual(view.values["members"][0]["value"], 209.0)
        with patch.object(game, "calc", wraps=game.calc) as calc:
            await query(target, "刻晴伤害排行")
            self.assertEqual([c.args[0] for c in calc.await_args_list], ["lookup"])
        self.assertIn("群管理员", await query(target, "关闭排行"))
        self.assertIn(
            "暂无排名",
            await query(Target.read({**self.event, "group_id": "200"}), "刻晴排行"),
        )

    async def test_rank_badges_use_both_metrics_and_group_settings(self):
        game = self.plugin.game
        target = Target.read({**self.event, "group_id": "100"})
        uid, rival = "100000101", "100000102"
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        char_id = str(avatar["id"])
        for who in (uid, rival):
            game.store.save_avatars("gs", who, {char_id: avatar})
            game.community.rankings.observe(target, "gs", who, [char_id])
        view = await game.profile(target, "gs", "面板列表" + uid)
        self.assertEqual(view.values["ranks"][char_id], {"rank": 2, "rankType": "dmg"})
        await game.community.rankings.query(game, target, "gs", "关闭排名", True, False)
        hidden = await game.profile(target, "gs", "面板列表" + uid)
        self.assertNotIn("ranks", hidden.values)

    async def test_five_rank_entry_rules_and_bot_scope(self):
        game = self.plugin.game
        rank = game.community.rankings
        uid = "100000101"
        starter = ["10000006", "10000015", "10000021"]
        roster = {i: {"id": int(i), "level": 60} for i in starter}
        game.store.save_avatars("gs", uid, roster)
        for rule, result in [(1, True), (2, False), (3, False), (4, True), (5, False)]:
            rank.entry_limit = lambda: rule
            self.assertEqual(bool(rank.qualified("bot", "gs", {uid})), result)
        rest = {str(i): {"id": i, "level": 50} for i in range(10000120, 10000133)}
        game.store.save_avatars("gs", uid, rest)
        self.assertEqual(rank.qualified("bot", "gs", {uid}), {uid})
        rank.entry_limit = lambda: 2
        owner = Target.read(self.event).owner
        game.vault.save(owner, "gs", uid, "cn", "fixture=only")
        self.assertEqual(rank.qualified("bot", "gs", {uid, "100000000"}), {uid})
        self.assertFalse(rank.qualified("other", "gs", {uid}))

    async def test_miao_alias_cross_game_and_protection(self):
        async def send(text):
            self.assertEqual(
                await self.plugin.community_command(text=text, **self.event),
                (True, None, 2),
            )

        for cmd in ("#喵喵别名设置 刻晴 双界", "#喵喵别名星铁设置 克拉拉 双界"):
            await send(cmd)
        await send("#喵喵别名删除 双界")
        self.ctx.send.text.assert_not_awaited()
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("精确删除", self.ctx.send.text.await_args.args[0])
        self.ctx.send.text.reset_mock()
        await send("#喵喵别名列表")
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            [call.args[0] for call in self.ctx.send.text.await_args_list],
            ["【原神自定义别名】\n刻晴：双界", "【星铁自定义别名】\n克拉拉：双界"],
        )
        await send("#喵喵别名原神设置 刻晴 安柏")
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("已被角色", self.ctx.send.text.await_args.args[0])
        await send("#喵喵别名原神删除 双界")
        await send("#喵喵别名删除 双界")
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("删除成功", self.ctx.send.text.await_args.args[0])

    async def test_character_alias_editor_and_forward(self):
        event = {**self.event, "group_id": "100"}
        self.ctx.api.call.return_value = {"retcode": 0}
        await self.plugin.community_command(text="#设置刻晴别名", **event)
        self.assertIn("多个用空格隔开", self.ctx.send.text.await_args.args[0])
        message = {
            **self.event["message"],
            "raw_message": [{"type": "text", "data": "云崽测试名 刻晴"}],
        }
        self.assertEqual(
            await self.plugin.followup(
                **{**event, "message": message, "user_id": "other"}
            ),
            {"action": "continue"},
        )
        self.assertEqual(
            await self.plugin.followup(**{**event, "message": message}),
            {"action": "abort"},
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "设置别名成功：云崽测试名")
        await self.plugin.community_command(text="#云崽测试名昵称", **event)
        heading, node = self.ctx.api.call.await_args.kwargs["params"]["messages"]
        self.assertIn("刻晴别名", heading["data"]["content"][0]["data"]["text"])
        self.assertIn("云崽测试名", node["data"]["content"][0]["data"]["text"])
        await self.plugin.community_command(text="#删除别名云崽测试名", **event)
        self.assertIn("成功", self.ctx.send.text.await_args.args[0])
        await self.plugin.community_command(text="#删除昵称刻晴", **event)
        self.assertIn("不能删除", self.ctx.send.text.await_args.args[0])
        await self.plugin.community_command(text="#设置刻晴别名", **self.event)
        self.assertIn("禁止私聊", self.ctx.send.text.await_args.args[0])

    async def test_wish_link_pagination_and_atomic_full_refresh(self):
        from yunzai import gacha_link

        link = gacha_link.parse_link(
            "https://webstatic.mihoyo.com/index.html?authkey=fixture&game_biz=hk4e_cn"
        )
        self.assertNotIn("fixture", repr(link))
        with self.assertRaises(ValueError):
            gacha_link.parse_link("https://mihoyo.com.example.org/?authkey=fixture")
        store = self.plugin.game.store
        target = Target.read(self.event)
        uid = "100000001"

        def pages(link, pool, cursor, *, page):
            if pool != 301 or page > 2:
                return []
            ids = range(30, 10, -1) if cursor == "0" else (10,)
            return [
                {
                    "uid": uid,
                    "id": str(i),
                    "name": "刻晴",
                    "time": "2026-01-01 00:00:00",
                    "gacha_type": "301",
                    "rank_type": "5",
                }
                for i in ids
            ]

        with patch.object(gacha_link, "read_page", side_effect=pages) as fetch:
            result = await gacha_link.sync(store, target.owner, link, False)
            self.assertIn("新增 21 条", result)
            fetch.reset_mock()
            self.assertIn(
                "新增 0 条", await gacha_link.sync(store, target.owner, link, False)
            )
            self.assertNotIn("11", [call.args[2] for call in fetch.call_args_list])

        def correction(link, pool, cursor, *, page):
            return [{**row, "name": "修正角色"} for row in pages(link, pool, cursor, page=page)]

        with patch.object(gacha_link, "read_page", side_effect=correction):
            await gacha_link.sync(store, target.owner, link, True)
        self.assertEqual(store.records(target.owner, "gs", uid)[0]["name"], "修正角色")
        self.assertFalse(store.records("other", "gs", uid))

    async def test_roster_routes_and_qualified_stats(self):
        from maibot_yunzai_services.game import PROFILE_PATTERN

        uid = "100000001"
        target = Target.read(self.event)
        game = self.plugin.game
        game.store.bind(target.owner, "gs", uid)
        row = json.loads((FIX / "keqing.json").read_bytes())
        game.store.save_avatars("gs", uid, {str(row["id"]): row})
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:

            async def query(text):
                self.assertIsNotNone(re.fullmatch(PROFILE_PATTERN, text))
                accepted = (await self.plugin.profile_command(text=text, **self.event))[0]
                await asyncio.gather(*self.plugin.inbox_tasks.values())
                return accepted

            self.assertTrue(await query("#喵喵查询"))
            self.assertEqual(deliver.await_args.args[1].mode, "roster")
            self.assertFalse(await query("#UID+" + uid))
            self.plugin.config.avatar_list = True
            for cmd in ["#UID+" + uid, "#" + uid, "#角色", "#五星角色"]:
                self.assertTrue(await query(cmd))
                self.assertEqual(deliver.await_args.args[1].mode, "roster")
            self.assertFalse(await query("#我的雷冰五星角色汇总"))
            self.plugin.config.profile_stat = True
            self.assertTrue(await query("#我的雷冰五星角色汇总"))
            view = deliver.await_args.args[1]
            self.assertEqual(
                (view.mode, view.values["elements"], view.values["star"]),
                ("stats", ["electro", "cryo"], 5),
            )
            self.assertTrue(await query("#我的周四五星天赋列表"))
            view = deliver.await_args.args[1]
            self.assertEqual((view.mode, view.values["talentDay"]), ("talentStats", 4))

    async def test_pilot_panel_requires_exact_group_account_and_plain_text(self):
        p = self.plugin
        p.config.groups = ["100", "101"]
        command = "#刻晴面板"
        text = {"type": "text", "data": command}
        event = {**self.event, "group_id": "100", "text": command}
        base = {**self.event["message"], "account_id": "90", "raw_message": [text]}
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "90",
            "YUNZAI_PANEL_PILOT_COMMAND": command,
        }
        with (
            patch.dict("os.environ", env),
            patch.object(p.game, "profile", new=AsyncMock(return_value="面板")) as profile,
            patch.object(p, "deliver", new=AsyncMock()) as send,
        ):
            for changes, message in [
                ({"group_id": ""}, base), ({"group_id": "101"}, base),
                ({}, {**base, "account_id": "91"}), ({"text": "#甘雨面板"}, base),
                ({}, {**base, "raw_message": [text, {"type": "at", "data": "90"}]}),
                ({}, {**base, "raw_message": []}),
                ({}, {**base, "raw_message": [None, text]}),
            ]:
                self.assertFalse((await p.profile_command(**{**event, **changes, "message": message}))[0])
            profile.assert_not_awaited()
            self.assertTrue((await p.profile_command(**{**event, "message": base}))[0])
            await asyncio.gather(*p.inbox_tasks.values())
            send.assert_awaited_once()

            with patch.dict(
                "os.environ",
                {"YUNZAI_PANEL_PILOT_COMMANDS": '["#甘雨面板", "*更新面板"]'},
            ):
                self.assertFalse((await p.profile_command(**{**event, "message": base}))[0])
                for text_command in ("#甘雨面板", "*更新面板"):
                    part = {"type": "text", "data": text_command}
                    message = {**base, "raw_message": [part]}
                    kwargs = {**event, "text": text_command, "message": message}
                    for changes in (
                        {"group_id": ""},
                        {"group_id": "101"},
                        {"message": {**message, "raw_message": [part, {"type": "at", "data": "90"}]}},
                    ):
                        self.assertFalse((await p.profile_command(**{**kwargs, **changes}))[0])
                    self.assertTrue((await p.profile_command(**kwargs))[0])
                await asyncio.gather(*p.inbox_tasks.values())
                self.assertEqual(send.await_count, 3)
                self.assertEqual(profile.await_args.args[1:3], ("sr", "更新面板"))

            for invalid in ("[]", '{"command":"#刻晴面板"}', '["#刻晴面板", "#十连"]'):
                with patch.dict("os.environ", {"YUNZAI_PANEL_PILOT_COMMANDS": invalid}):
                    self.assertTrue(p.help_pilot_active)
                    self.assertFalse((await p.profile_command(**{**event, "message": base}))[0])

    async def test_pilot_environment_changes_apply_to_the_same_instance(self):
        plugin = self.plugin
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        command = "#刻晴面板"
        group = "100"
        environment = {
            "YUNZAI_HELP_PILOT_GROUP": group,
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": '["#刻晴面板"]',
            "YUNZAI_PANEL_PILOT_COMMAND": "#刻晴面板",
        }
        kwargs = {
            **self.event,
            "group_id": group,
            "text": command,
            "message": {
                **self.event["message"],
                "raw_message": [{"type": "text", "data": command}],
                "message_info": {
                    "additional_config": {"snowluma_onebot_text_only": True},
                },
            },
        }
        target = Target.read(kwargs)
        key = "YUNZAI_PANEL_PILOT_COMMANDS"
        with patch.dict("os.environ", environment) as active:
            self.assertEqual(plugin.pilot_group_family(target, kwargs), "profile")
            for value in (
                '["#甘雨面板"]',
                '["#刻晴面板", 2]',
                '["#刻晴面板", "#十连"]',
                "",
            ):
                with patch.dict("os.environ", {key: value}):
                    self.assertIsNone(plugin.pilot_group_family(target, kwargs))
            active.pop(key)
            self.assertEqual(plugin.pilot_group_family(target, kwargs), "profile")
            for non_text in (None, 1, [], {}):
                self.assertIsNone(
                    plugin.pilot_group_family(target, {**kwargs, "text": non_text})
                )

    async def test_verified_panel_pilot_aborts_before_native_and_fails_closed(self):
        plugin = self.plugin
        target_group = "100"
        target_account = "bot"
        plugin.config.groups = [target_group]
        plugin.config.panel_pilot_require_raw_text = True
        raw = [{"type": "text", "data": "#刻"}, {"type": "text", "data": "晴面板"}]
        event = {
            **self.event, "group_id": target_group,
            "message": {
                **self.event["message"], "raw_message": raw,
                "processed_plain_text": "#刻晴面板",
                "message_info": {"additional_config": {}},
            },
        }
        marker = event["message"]["message_info"]["additional_config"]
        with (
            patch.dict("os.environ", {
                "YUNZAI_HELP_PILOT_GROUP": target_group,
                "YUNZAI_PANEL_PILOT_ACCOUNT": target_account,
                "YUNZAI_PANEL_PILOT_COMMANDS": '["#刻晴面板"]',
            }),
            patch.object(plugin, "enqueue") as queued,
        ):
            for value in (None, False, "true", 1):
                marker["snowluma_onebot_text_only"] = value
                self.assertEqual(await plugin.followup(**event), {"action": "continue"})
            queued.assert_not_called()
            marker["snowluma_onebot_text_only"] = True
            self.assertEqual(
                await plugin.followup(**{**event, "group_id": "101"}), {"action": "continue"}
            )
            self.assertEqual(await plugin.followup(**event), {"action": "abort"})
            self.assertEqual(
                await plugin.profile_command(**event, text="#刻晴面板"), (False, None, 0)
            )
            queued.assert_called_once()

    async def test_strict_pilot_suppresses_host_only_for_legacy_bot_mentions(self):
        plugin = self.plugin
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": '["#刻晴面板"]',
        }
        bot = {"type": "at", "data": {"target_user_id": "bot"}}
        peer = {"type": "at", "data": {"target_user_id": "56789"}}

        def event(text=" #刻晴面板", *, group="100", account="bot", extra=(), marker=False):
            return {
                **self.event,
                "group_id": group,
                "message": {
                    **self.event["message"],
                    "account_id": account,
                    "processed_plain_text": "@机器人" + text,
                    "raw_message": [bot, {"type": "text", "data": text}, *extra],
                    "message_info": {
                        "additional_config": {"snowluma_onebot_text_only": marker}
                    },
                },
            }

        with patch.dict("os.environ", env), patch.object(plugin, "enqueue") as queued:
            self.assertEqual(await plugin.followup(**event()), {"action": "abort"})
            for untouched in (
                event(" 普通聊天"), event(" #甘雨面板"), event(group="101"),
                event(account="other"), event(extra=[peer]), event(marker=None),
                event(extra=[{"type": "image", "data": "synthetic"}]),
                event(extra=[{"type": "reply", "data": "123"}]),
            ):
                self.assertEqual(await plugin.followup(**untouched), {"action": "continue"})
            plugin.config.panel_pilot_require_raw_text = False
            self.assertEqual(await plugin.followup(**event()), {"action": "continue"})
            queued.assert_not_called()

    async def test_strict_pilot_keqing_damage_and_artifacts_each_send_one_image(self):
        plugin = self.plugin
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        commands = ["#刻晴伤害", "#刻晴圣遗物"]
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": json.dumps(["#刻晴面板"]),
        }

        def event(command, *, group="100", marker=True, extra=()):
            return {
                **self.event,
                "group_id": group,
                "message": {
                    **self.event["message"],
                    "processed_plain_text": command,
                    "raw_message": [{"type": "text", "data": command}, *extra],
                    "message_info": {
                        "additional_config": {"snowluma_onebot_text_only": marker},
                    },
                },
            }

        target = Target.read(event(commands[0]))
        uid = "100000001"
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        plugin.game.store.bind(target.owner, "gs", uid)
        plugin.game.store.save_avatars("gs", uid, {str(avatar["id"]): avatar})
        with patch.dict("os.environ", env):
            for command in commands:
                self.assertEqual(
                    await plugin.followup(**event(command)), {"action": "continue"}
                )
            with patch.dict(
                "os.environ", {"YUNZAI_PANEL_PILOT_COMMANDS": json.dumps(commands)}
            ):
                for command in commands:
                    with self.subTest(command=command):
                        for untouched in (
                            event(command, group="101"),
                            event(command, group=""),
                            event(command, marker=None),
                            event(command + " "),
                            event(
                                command,
                                marker=False,
                                extra=[{"type": "at", "data": {"qq": "peer"}}],
                            ),
                            event(
                                command,
                                marker=False,
                                extra=[{"type": "image", "data": "sample"}],
                            ),
                        ):
                            self.assertEqual(
                                await plugin.followup(**untouched),
                                {"action": "continue"},
                            )
                        addressed = event(
                            command,
                            marker=False,
                            extra=[{"type": "at", "data": {"qq": "bot"}}],
                        )
                        self.assertEqual(
                            await plugin.followup(**addressed), {"action": "abort"}
                        )
                        self.assertFalse(plugin.inbox_tasks)
                        self.assertEqual(
                            await plugin.followup(**event(command)), {"action": "abort"}
                        )
                        self.assertEqual(
                            await plugin.profile_command(
                                **event(command), text=command
                            ),
                            (False, None, 0),
                        )
                        await asyncio.gather(*plugin.inbox_tasks.values())
                        self.ctx.send.text.assert_not_awaited()
                        images = [
                            call.args[0] for call in self.ctx.send.image.await_args_list
                        ]
                        for call in self.ctx.api.call.await_args_list:
                            images.extend(
                                part["data"]["file"].removeprefix("base64://")
                                for part in call.kwargs.get("params", {}).get(
                                    "message", []
                                )
                                if part["type"] == "image"
                            )
                        self.assertEqual(len(images), 1)
                        png = base64.b64decode(images[0])
                        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
                        self.assertGreater(len(png), 10_000)
                        self.ctx.send.image.reset_mock()
                        self.ctx.api.call.reset_mock()

    async def test_strict_pilot_formal_genshin_queries_keep_normal_views(self):
        plugin = self.plugin
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        plugin.config.group_rank = True
        examples = {
            "#神里绫华伤害": "dmg",
            "#神里绫华圣遗物": "artis",
            "#神里绫华图鉴": "wiki",
            "#神里绫华命座": "cons",
            "#群排名最强神里绫华": "rank",
        }

        def event(text):
            return {
                **self.event,
                "group_id": "100",
                "message": {
                    **self.event["message"],
                    "processed_plain_text": text,
                    "raw_message": [{"type": "text", "data": text}],
                    "message_info": {
                        "additional_config": {"snowluma_onebot_text_only": True}
                    },
                },
            }

        target = Target.read(event(next(iter(examples))))
        uid, role = "100000101", 10000002
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        avatar.update(id=role, elem="cryo")
        plugin.game.store.bind(target.owner, "gs", uid)
        plugin.game.store.save_avatars("gs", uid, {str(role): avatar})
        plugin.community.rankings.observe(target, "gs", uid, [role])
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": json.dumps(list(examples)),
        }
        from plugin import render_miao

        with (
            patch.dict("os.environ", env),
            patch(
                "maibot_yunzai_services.abyss_stats.get",
                side_effect=ValueError("offline"),
            ),
            patch("plugin.render_miao", wraps=render_miao) as render,
        ):
            for command, expected in examples.items():
                with self.subTest(command=command):
                    incoming = event(command)
                    self.assertEqual(
                        await plugin.followup(**incoming), {"action": "abort"}
                    )
                    await asyncio.gather(*plugin.inbox_tasks.values())
                    self.ctx.send.text.assert_not_awaited()
                    self.assertEqual(render.call_args.args[0].mode, expected)
                    images = [
                        call.args[0] for call in self.ctx.send.image.await_args_list
                    ]
                    for call in self.ctx.api.call.await_args_list:
                        images.extend(
                            part["data"]["file"].removeprefix("base64://")
                            for part in call.kwargs.get("params", {}).get("message", [])
                            if part["type"] == "image"
                        )
                    self.assertEqual(len(images), 1)
                    self.assertTrue(base64.b64decode(images[0]).startswith(b"\x89PNG"))
                    self.ctx.send.image.reset_mock()
                    self.ctx.api.call.reset_mock()

    async def test_notes_and_role_card_distinguish_official_security_errors(self):
        from genshin.errors import GeetestError

        plugin = self.plugin
        target = Target.read(self.event)
        uid = "100000101"
        plugin.game.vault.save(target.owner, "gs", uid, "cn", "fixture=authorization")
        provider = SimpleNamespace(
            default_game="genshin",
            get_genshin_notes=AsyncMock(),
            request_game_record=AsyncMock(),
        )
        limited = "米游社对该账号的查询施加了安全限制，暂时无法查询，无需重新绑定。"
        verification = "米游社要求完成真人验证，暂时无法查询，无需重新绑定。"
        cases = [
            (GeetestError({"retcode": code, "message": "PRIVATE_FIXTURE"}), hint)
            for code, hint in (
                (5003, limited),
                (10041, limited),
                (1034, verification),
                (10035, verification),
            )
        ] + [
            (OSError("PRIVATE_FIXTURE"), None),
            (ImportError("PRIVATE_FIXTURE"), None),
        ]
        with patch("genshin.Client", return_value=provider):
            for error, hint in cases:
                for text, command, request, expected in (
                    (
                        "#体力",
                        plugin.account_command,
                        provider.get_genshin_notes,
                        f"UID {uid} 便笺查询失败，请检查米游社授权或服务连通性",
                    ),
                    (
                        "#角色卡片",
                        plugin.chronicle_command,
                        provider.request_game_record,
                        "请求失败，请检查账号授权、服务连通性和插件依赖",
                    ),
                ):
                    with self.subTest(command=text, error=type(error).__name__):
                        request.reset_mock(side_effect=True)
                        request.side_effect = error
                        self.ctx.send.text.reset_mock()
                        self.assertTrue((await command(**self.event, text=text))[0])
                        await asyncio.gather(*plugin.inbox_tasks.values())
                        request.assert_awaited_once()
                        self.ctx.send.text.assert_awaited_once()
                        if hint:
                            expected = f"UID {uid} {hint}" if text == "#体力" else hint
                        self.assertEqual(
                            self.ctx.send.text.await_args.args[0], expected
                        )
        self.ctx.send.image.assert_not_awaited()
        self.assertEqual(plugin.game.vault.uids(target.owner, "gs"), [uid])

    async def test_strict_pilot_queries_notes_and_role_card_with_only_authorized_data(
        self,
    ):
        from tools.panel_cutover import render_guard
        from yunzai.chronicle import PATTERN as CHRONICLE_PATTERN
        from yunzai.game import ACCOUNT_PATTERN

        plugin = self.plugin
        note, card = "#体力", "#角色卡片"
        names = {note: plugin.account_command, card: plugin.chronicle_command}
        self.assertTrue(re.fullmatch(ACCOUNT_PATTERN, note))
        self.assertTrue(re.fullmatch(CHRONICLE_PATTERN, card))
        self.assertIn(card, render_guard("90", "100", list(names)))
        with self.assertRaises(ValueError):
            render_guard("90", "100", [note, "#我的战绩"])
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": json.dumps(list(names)),
        }
        uid = "100000101"

        def event(command, mention="", group="100"):
            at = [{"type": "at", "data": {"target_user_id": mention}}] if mention else []
            return {
                **self.event,
                "group_id": group,
                "message": {
                    **self.event["message"],
                    "processed_plain_text": ("@群友 " if mention else "") + command,
                    "raw_message": at + [{"type": "text", "data": command}],
                    "message_info": {
                        "user_info": {"user_id": self.event["user_id"], "user_cardname": f"合成 {uid}"},
                        "additional_config": {"snowluma_onebot_text_only": not mention},
                    },
                },
            }

        async def query(command):
            self.assertEqual(await plugin.followup(**event(command)), {"action": "abort"})
            self.assertEqual(await names[command](**event(command), text=command), (False, None, 0))
            await asyncio.gather(*plugin.inbox_tasks.values())

        target = Target.read(event(note))
        with (
            patch.dict("os.environ", env),
            patch("genshin.Client") as factory,
            patch(
                "maibot_yunzai_services.rank_faces._download",
                side_effect=OSError("offline fixture"),
            ),
        ):
            for command in names:
                self.assertEqual(await plugin.followup(**event(command, "bot")), {"action": "abort"})
                self.assertEqual(await plugin.followup(**event(command, "12346")), {"action": "continue"})
                self.assertEqual(await plugin.followup(**event(command, group="101")), {"action": "continue"})
            self.ctx.send.text.assert_not_awaited()
            self.ctx.send.image.assert_not_awaited()
            with patch.object(
                plugin, "group_options", return_value={"disable": ["体力查询", "角色查询"]}
            ):
                for command in names:
                    self.assertEqual(await plugin.followup(**event(command)), {"action": "continue"})
            self.ctx.send.text.assert_not_awaited()
            for command in names:
                await query(command)
                self.assertIn("绑定UID", self.ctx.send.text.await_args.args[0])
            plugin.config.private_enabled = False
            for command in names:
                await query(command)
                self.assertEqual(
                    self.ctx.send.text.await_args.args[0], "当前试用账号尚未绑定原神 UID，本次无法查询。"
                )
            self.assertEqual(plugin.game.store.bindings(target.owner, "gs"), [])

            plugin.game.store.bind(target.owner, "gs", uid)
            # An unrelated member owns the same UID but has never shared authorization.
            other = Target.read({**event(note), "user_id": "12346"})
            plugin.game.vault.save(other.owner, "gs", uid, "cn", "fixture=unshared")
            for command in names:
                await query(command)
                self.assertEqual(
                    self.ctx.send.text.await_args.args[0], "当前试用账号暂无可用的原神查询授权，本次无法查询。"
                )
            plugin.config.private_enabled = True
            for command in names:
                await query(command)
                self.assertIn("私聊", self.ctx.send.text.await_args.args[0])
            plugin.config.private_enabled = False
            with patch.dict("os.environ") as normal_env:
                normal_env.pop("YUNZAI_HELP_PILOT_GROUP", None)
                normal_env.pop("YUNZAI_PANEL_PILOT_COMMANDS", None)
                normal_env.pop("YUNZAI_PANEL_PILOT_COMMAND", None)
                for command, callback in names.items():
                    self.assertTrue((await callback(**event(command), text=command))[0])
                    await asyncio.gather(*plugin.inbox_tasks.values())
                    self.assertIn("私聊", self.ctx.send.text.await_args.args[0])
            self.ctx.send.image.assert_not_awaited()
            factory.assert_not_called()

            plugin.game.vault.save(target.owner, "gs", uid, "cn", "fixture=sender")
            provider = SimpleNamespace(
                default_game="genshin",
                get_genshin_notes=AsyncMock(return_value={
                    "current_resin": 36, "max_resin": 200, "resin_recovery_time": 7200,
                    "home_coin_recovery_time": 0, "current_home_coin": 100, "max_home_coin": 2400,
                    "finished_task_num": 2, "total_task_num": 4, "is_extra_task_reward_received": False,
                    "current_expedition_num": 0, "max_expedition_num": 5,
                    "remain_resin_discount_num": 3, "resin_discount_num_limit": 3,
                    "expeditions": [], "transformer": {"obtained": False},
                }),
                request_game_record=AsyncMock(return_value={
                    "stats": {"active_day_number": 7, "achievement_number": 9},
                    "role": {"level": 45}, "avatars": [],
                }),
            )
            factory.return_value = provider
            for command in names:
                await query(command)
            self.assertEqual([called.kwargs["cookies"] for called in factory.call_args_list], ["fixture=sender"] * 2)
            provider.get_genshin_notes.assert_awaited_once_with(int(uid), return_raw_data=True)
            provider.request_game_record.assert_awaited_once()
            self.assertEqual(provider.request_game_record.await_args.args, ("index",))
            self.assertEqual(self.ctx.send.image.await_count, 2)
            for image_call in self.ctx.send.image.await_args_list:
                self.assertTrue(base64.b64decode(image_call.args[0]).startswith(b"\x89PNG\r\n\x1a\n"))

            provider.get_genshin_notes.side_effect = OSError("upstream fixture")
            provider.request_game_record.side_effect = OSError("upstream fixture")
            await query(note)
            self.assertEqual(
                self.ctx.send.text.await_args.args[0],
                f"UID {uid} 便笺查询失败，请检查米游社授权或服务连通性",
            )
            await query(card)
            self.assertEqual(
                self.ctx.send.text.await_args.args[0],
                "请求失败，请检查账号授权、服务连通性和插件依赖",
            )

    async def test_strict_pilot_routes_only_whitelisted_read_only_group_rank(self):
        from tools.panel_cutover import render_guard
        from yunzai.community import COMMUNITY_PATTERN

        plugin = self.plugin
        command = "#群排名最强刻晴"
        self.assertTrue(re.fullmatch(COMMUNITY_PATTERN, command))
        self.assertIn(command, render_guard("90", "100", ["#刻晴面板", command]))
        for maintenance in ("#启用排名", "#关闭排名", "#刷新排名", "#重置排名"):
            with self.assertRaises(ValueError):
                render_guard("90", "100", [command, maintenance])

        plugin.config.groups = ["100"]
        plugin.config.owners = []
        plugin.config.panel_pilot_require_raw_text = True
        plugin.config.group_rank = True
        env = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": json.dumps(["#刻晴面板", command]),
        }

        def event(text=command, *, marker=True, group="100", extra=None):
            return {
                **self.event,
                "group_id": group,
                "message": {
                    **self.event["message"],
                    "processed_plain_text": text,
                    "message_info": {
                        "additional_config": {"snowluma_onebot_text_only": marker}
                    },
                    "raw_message": [{"type": "text", "data": text}] + (extra or []),
                },
            }

        target = Target.read(event())
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        uid, char_id = "100000101", str(avatar["id"])
        plugin.game.store.save_avatars("gs", uid, {char_id: avatar})
        plugin.community.rankings.observe(target, "gs", uid, [char_id])
        with (
            patch.dict("os.environ", env),
            patch.object(plugin, "enqueue", wraps=plugin.enqueue) as enqueue,
            patch.object(plugin, "deliver", new=AsyncMock()) as send,
        ):
            for ignored in (
                event(group="101"),
                event(group=""),
                event(marker=False),
                event(marker=None),
                event("#群排名最强甘雨"),
                event("#刷新排名"),
                event(extra=[{"type": "at", "data": {"qq": "24680"}}]),
                event(extra=[{"type": "reply", "data": "9"}, {"type": "image", "data": "fixture"}]),
            ):
                self.assertEqual(await plugin.followup(**ignored), {"action": "continue"})
                self.assertEqual(
                    await plugin.community_command(
                        **ignored, text=ignored["message"]["processed_plain_text"]
                    ),
                    (False, None, 0),
                )
            with patch.object(plugin, "group_options", return_value={"disable": ["群排行"]}):
                self.assertEqual(await plugin.followup(**event()), {"action": "continue"})
            enqueue.assert_not_called()
            send.assert_not_awaited()
            self.assertEqual(await plugin.followup(**event()), {"action": "abort"})
            self.assertEqual(await plugin.community_command(**event(), text=command), (False, None, 0))
            enqueue.assert_called_once()
            await asyncio.gather(*plugin.inbox_tasks.values())
            send.assert_awaited_once()
            view = send.await_args.args[1]
            self.assertEqual(
                (view.mode, view.values["title"], view.values["metric"]),
                ("rank", "#刻晴排行", "damage"),
            )
            self.ctx.api.call.assert_not_awaited()

            plugin.config.group_rank = False
            self.assertEqual(await plugin.followup(**event()), {"action": "abort"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertIn("群面板排名功能已禁用", send.await_args.args[1])

            plugin.config.group_rank = True
            with plugin.game.store.connection(True) as db:
                db.execute("UPDATE rank_groups SET enabled=0 WHERE account=? AND grp=?", ("bot", "100"))
            self.assertEqual(await plugin.followup(**event()), {"action": "abort"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertIn("本群已关闭群排名", send.await_args.args[1])
            self.assertEqual(send.await_count, 3)
            self.assertEqual(enqueue.call_count, 3)

            plugin.config.panel_pilot_require_raw_text = False
            self.assertEqual(await plugin.followup(**event()), {"action": "continue"})
            self.assertEqual(await plugin.community_command(**event(), text=command), (False, None, 0))
            self.assertEqual(enqueue.call_count, 3)

    async def test_pilot_only_replies_to_help_in_the_selected_group(self):
        from tools.watchdog_pilot import HELP_NAME, help_commands, prepare, release_help
        from maibot_yunzai_services.game import HELP_PATTERN

        p = self.plugin
        p.config.help_pilot = True
        p.config.groups = ["100"]
        event = {**self.event, "group_id": "100"}
        with patch.object(p, "deliver", new=AsyncMock()) as send:
            for cmd in help_commands():
                self.assertTrue(re.fullmatch(HELP_PATTERN, cmd))
                self.assertTrue((await p.help_command(text=cmd, **event))[0])
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_count, 27)
            for outside in [self.event, {**self.event, "group_id": "101"}]:
                self.assertFalse((await p.help_command(text="#喵喵帮助", **outside))[0])
            self.assertFalse((await p.simulation_command(text="#十连", **event))[0])
            for word in ["#老婆", "#抽卡记录", "#喵喵帮助", "你好"]:
                message = {
                    **self.event["message"],
                    "raw_message": [{"type": "text", "data": word}],
                }
                self.assertEqual(
                    await p.followup(**{**event, "message": message}),
                    {"action": "continue"},
                )
            msg = {
                **self.event["message"],
                "raw_message": [{"type": "text", "data": "#菜单"}],
            }
            self.assertEqual(
                await p.generic_help_hook(**{**event, "message": msg}),
                {"action": "continue"},
            )
            p.config.generic_help = True
            self.assertEqual(
                await p.generic_help_hook(**{**event, "message": msg}),
                {"action": "abort"},
            )
            await asyncio.gather(*p.inbox_tasks.values())
            self.assertEqual(send.await_count, 28)
        defaults = {"default": {"disable": ["禁用示例"]}, "90:100": {"singleCD": 2000}}
        custom = {100: {"disable": ["十连"]}, "90:default": {"onlyReplyAt": 2}}
        candidate = release_help(defaults, custom, "90", "100")
        self.assertEqual(
            candidate["90:100"], {"singleCD": 2000, "disable": ["十连", HELP_NAME]}
        )
        self.assertNotIn("90:100", custom)
        self.assertEqual(candidate[100], custom[100])
        rules = {
            "rule_groups": {
                "room": [{"name": "屏蔽喵喵插件命令", "action": {"kind": "block"}}]
            },
            "routes": [{"group": ["*"], "user": ["*"], "use": ["room"]}],
        }
        routed = prepare(rules, "100", help_commands())
        new = routed["routes"][0]
        self.assertEqual(new["group"], ["100"])
        pattern = routed["rule_groups"][new["use"][0]][0]["condition"][0]["pattern"]
        self.assertTrue(all(re.fullmatch(pattern, text) for text in help_commands()))
        self.assertFalse(
            any(
                re.fullmatch(pattern, text)
                for text in ("帮助", "#菜单", "#喵喵帮助一下", "#十连")
            )
        )
        self.assertEqual(routed["routes"][1], rules["routes"][0])

    async def test_group_uses_exact_upstream_plugin_names(self):
        event = {**self.event, "group_id": "100"}
        self.plugin.legacy_groups["bot"] = {"100": {"enable": ["喵喵:喵喵帮助"]}}
        await self.plugin.help_command(text="#喵喵帮助", **event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.ctx.send.image.assert_awaited_once()
        self.assertFalse(
            (await self.plugin.chronicle_command(text="#七圣查询卡组", **event))[0]
        )
        self.plugin.legacy_groups["bot"]["100"] = {"disable": ["喵喵:喵喵帮助"]}
        self.assertFalse((await self.plugin.help_command(text="#喵喵帮助", **event))[0])
        self.ctx.send.image.assert_awaited_once()

    async def test_group_alias_and_mention_dispatch_once(self):
        self.plugin.legacy_groups["bot"] = {
            "100": {"onlyReplyAt": 1, "botAlias": ["云崽"]}
        }
        event = {**self.event, "group_id": "100"}

        def msg(text):
            return {
                **event,
                "message": {
                    **self.event["message"],
                    "raw_message": [{"type": "text", "data": text}],
                },
            }

        self.assertEqual(
            await self.plugin.followup(**msg("云崽天气不错")), {"action": "continue"}
        )
        self.assertEqual(
            await self.plugin.followup(**msg("云崽#绑定100000001")), {"action": "abort"}
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.ctx.send.image.assert_awaited_once()
        await self.plugin.account_command(
            text="#绑定100000002", **msg("#绑定100000002")
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.ctx.send.image.assert_awaited_once()

    async def test_activity_warning_sent_once_per_group(self):
        from maibot_yunzai_services.subscriptions import subscribe
        from datetime import datetime, timezone

        target = Target.read({**self.event, "group_id": "100"})
        subscribe(self.plugin.game.store, target, "gs", "到期活动")
        schedule = MagicMock()
        schedule.now.return_value = datetime(
            2026, 11, 26, 12, tzinfo=timezone(timedelta(hours=8))
        )
        with (
            patch("maibot_yunzai_services.community.datetime", schedule),
            patch(
                "maibot_yunzai_services.news.activity_warning",
                return_value={
                    "first": [{"type": "text", "data": {"text": "第一条"}}],
                    "second": [{"type": "text", "data": {"text": "第二条"}}],
                },
            ),
            patch.object(
                self.plugin.chat_tools,
                "send_parts",
                side_effect=[True, ValueError(), True],
            ) as send,
        ):
            self.assertEqual(await self.plugin.community.tick(self.plugin), 1)
            self.assertEqual(await self.plugin.community.tick(self.plugin), 1)
            self.assertEqual(await self.plugin.community.tick(self.plugin), 0)
            self.assertEqual(
                [call.args[2][0]["data"]["text"] for call in send.await_args_list],
                ["第一条", "第二条", "第二条"],
            )

    async def test_tcg_and_personal_battle_dispatch(self):
        game = self.plugin.game
        target = Target.read(self.event)
        game.store.bind(target.owner, "gs", "100000001")
        client = MagicMock()
        client.request_game_record = AsyncMock(
            return_value={"deck_list": [{"id": 3}], "nickname": "旅行者"}
        )
        client.get_stygian_onslaught = AsyncMock(
            return_value=[{}, {"mp": {"has_data": False}}]
        )
        with patch.object(game.vault, "client", return_value=client):
            await self.plugin.chronicle_command(text="#七圣查询卡组3", **self.event)
            self.ctx.send.image.assert_awaited_once()
            await self.plugin.chronicle_command(text="#喵喵上期幽境组队", **self.event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertIn("暂未获得上期", self.ctx.send.text.await_args.args[0])
            await self.plugin.chronicle_command(text="#幽境", **self.event)
            client.get_stygian_onslaught.assert_awaited_once()

    async def test_news_cursor_retries_and_filters(self):
        from time import time
        from maibot_yunzai_services.subscriptions import subscribe

        target = Target.read({**self.event, "group_id": "100"})
        store = self.plugin.game.store
        subscribe(store, target, "gs", "资讯")
        with store.connection(True) as conn:
            conn.execute(
                "INSERT INTO news_settings VALUES(?,?)",
                (target.account, '{"maxNum": 2}'),
            )
        now = int(time())
        posts = [
            ("5", "版本", now),
            ("4", "剧情", now),
            ("3", "纪行", now),
            ("2", "过期", now - 7201),
        ]
        delivered = AsyncMock(side_effect=[RuntimeError("发送失败"), None, None])
        with patch(
            "maibot_yunzai_services.community.fetch_news", return_value=posts
        ), patch(
            "maibot_yunzai_services.news.article",
            new=AsyncMock(side_effect=lambda service, game, post: post),
        ), patch.object(
            self.plugin, "deliver", delivered
        ):
            self.assertEqual(await self.plugin.community.tick(self.plugin), 0)
            self.assertEqual(
                await self.plugin.community.tick(
                    self.plugin, (target.account, "gs", "资讯")
                ),
                2,
            )
            self.assertEqual(await self.plugin.community.tick(self.plugin), 0)
        self.assertEqual(
            [c.args[1] for c in delivered.await_args_list], ["4", "4", "5"]
        )

    async def test_notes_reply_per_credential_uid(self):
        vault = self.plugin.game.vault
        owner = Target.read(self.event).owner
        for uid in ["100000001", "100000002"]:
            vault.save(owner, "gs", uid, "cn", "test=fixture")
        note = {
            "current_resin": 36,
            "max_resin": 200,
            "resin_recovery_time": "7200",
            "home_coin_recovery_time": "0",
            "current_home_coin": 100,
            "max_home_coin": 2400,
            "transformer": {"obtained": False},
            "finished_task_num": 2,
            "total_task_num": 4,
            "is_extra_task_reward_received": False,
            "expeditions": [],
            "current_expedition_num": 0,
            "max_expedition_num": 5,
            "remain_resin_discount_num": 3,
            "resin_discount_num_limit": 3,
        }
        provider = SimpleNamespace(get_genshin_notes=AsyncMock(return_value=note))
        with patch.object(vault, "client", return_value=provider):
            await self.plugin.account_command(text="#体力", **self.event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            provider.get_genshin_notes.await_args_list,
            [
                call(100000001, return_raw_data=True),
                call(100000002, return_raw_data=True),
            ],
        )
        self.assertEqual(self.ctx.send.image.await_count, 2)
        for image_call in self.ctx.send.image.await_args_list:
            raw = base64.b64decode(image_call.args[0])
            self.assertEqual(struct.unpack(">II", raw[16:24]), (600, 548))

    async def test_cards_use_owned_live_roster_and_cache(self):
        game = self.plugin.game
        target = Target.read(self.event)
        uid = "100000101"
        game.store.bind(target.owner, "gs", uid)
        game.vault.save(target.owner, "gs", uid, "cn", "fixture=only")
        row = json.loads((FIX / "keqing.json").read_bytes())
        with patch.object(
            game, "mys_avatars", new=AsyncMock(return_value={str(row["id"]): row})
        ) as refresh:
            card = await self.plugin.cards.display(game, target, "gs", "", False, True)
            self.assertEqual(card.values["avatar"]["id"], row["id"])
            await self.plugin.cards.display(game, target, "gs", "", False, True)
            refresh.assert_awaited_once()
            game.vault.delete(target.owner, "gs", uid)
            reply = await self.plugin.cards.display(game, target, "gs", "", False, True)
            self.assertIsInstance(reply, str)

    async def test_character_card_and_poke_notice(self):
        game = self.plugin.game
        target = Target.read(self.event)
        row = json.loads((FIX / "keqing.json").read_bytes())
        game.store.bind(target.owner, "gs", "100000001")
        game.store.save_avatars("gs", "100000001", {str(row["id"]): row})
        self.ctx.api.call.return_value = {"retcode": 0, "data": {"message_id": "40"}}

        async def receive(content, parts=None, **options):
            message = {
                **self.event["message"],
                "message_id": "20",
                "raw_message": parts or [{"type": "text", "data": content}],
                **options,
            }
            return await self.plugin.followup(**{**self.event, "message": message})

        self.assertEqual(await receive("#随便聊聊"), {"action": "continue"})
        await receive("#老婆设置刻晴")
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("已经设置：刻晴", self.ctx.send.text.await_args.args[0])
        self.assertEqual(await receive("#刻晴"), {"action": "abort"})
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        media = self.ctx.api.call.await_args.kwargs["params"]["message"][0]
        self.assertEqual(media["type"], "image")
        self.assertTrue(media["data"]["file"].startswith("base64://iVBOR"))
        self.assertEqual(
            await receive(
                "",
                [
                    {"type": "reply", "data": {"target_message_id": "40"}},
                    {"type": "text", "data": "#原图"},
                ],
            ),
            {"action": "abort"},
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        original = self.ctx.api.call.await_args.kwargs["params"]["message"][0]
        self.assertEqual(original["type"], "image")
        self.assertTrue(original["data"]["file"].startswith("base64://"))
        extra = {
            "napcat_notice_type": "notify",
            "napcat_notice_sub_type": "poke",
            "napcat_notice_payload": {"target_id": "someone"},
        }
        self.assertEqual(
            await receive("poke", is_notify=True, additional_config=extra),
            {"action": "continue"},
        )
        extra["napcat_notice_payload"]["target_id"] = target.account
        self.assertEqual(
            await receive("poke", is_notify=True, additional_config=extra),
            {"action": "abort"},
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.api.call.await_count, 3)

    async def test_character_card_chooses_public_uid_and_reserves_alias_commands(self):
        plugin = self.plugin
        event = {**self.event, "group_id": "101"}
        sender = Target.read(event)
        friend = "54321"
        other = Target(sender.platform, sender.account, friend, sender.group, "", "")
        plugin.game.store.bind(sender.owner, "gs", "100000001")
        plugin.game.store.bind(other.owner, "gs", "100000002")
        plugin.game.store.alias("account:" + sender.account, "gs", "喵喵别名列表", "刻晴")
        self.assertTrue(plugin.cards.matches_card(sender, "gs", "喵喵别名列表"))

        async def receive(text, *, mention=True):
            parts = [{"type": "text", "data": text}]
            if mention:
                parts.append({"type": "at", "data": {"qq": friend}})
            message = {**event["message"], "raw_message": parts}
            return await plugin.followup(**{**event, "message": message})

        with (
            patch.object(plugin.game, "recent_roster", new=AsyncMock(return_value={})) as roster,
            patch("plugin.render_miao", return_value=b"card") as render,
        ):
            self.assertEqual(await receive("#喵喵别名列表", mention=False), {"action": "continue"})
            roster.assert_not_awaited()
            self.assertEqual(await receive("#刻晴老婆卡片"), {"action": "abort"})
            await asyncio.gather(*plugin.inbox_tasks.values())
            roster.assert_awaited_once()
            request = roster.await_args.args
            self.assertEqual(request[0].owner, sender.owner)
            self.assertEqual(request[1:], ("gs", "100000002", 120))
            self.assertEqual(render.call_args.args[0].values["uid"], "100000002")
            self.assertEqual(plugin.game.store.bindings(sender.owner, "gs"), ["100000001"])

    async def test_character_relation_refreshes_the_selected_roles_game(self):
        plugin = self.plugin
        target = Target.read(self.event)
        plugin.game.store.bind(target.owner, "gs", "100000001")
        plugin.game.store.bind(target.owner, "sr", "900000001")
        plugin.game.store.alias("account:" + target.account, "sr", "海风铃", "海瑟音")
        self.assertEqual(
            await plugin.cards.display(plugin.game, target, "gs", "老婆设置海风铃", False),
            "老婆已经设置：海瑟音",
        )
        picture = {"img": "fixture.png", "width": 10, "height": 10, "mode": "bottom"}
        with (
            patch.object(plugin.cards.gallery, "choose", return_value=picture),
            patch.object(plugin.game, "recent_roster", new=AsyncMock(return_value={})) as roster,
        ):
            view = await plugin.cards.display(plugin.game, target, "gs", "老婆", False)
        roster.assert_awaited_once_with(target, "sr", "900000001", 3600)
        self.assertEqual(view.values["game"], "sr")
        self.assertEqual(view.values["uid"], "900000001")

    async def test_character_card_hook_queues_roster_and_original_in_chat_order(self):
        target = Target.read(self.event)
        uid = "100000101"
        self.plugin.game.store.bind(target.owner, "gs", uid)
        row = json.loads((FIX / "keqing.json").read_bytes())
        started, release = asyncio.Event(), asyncio.Event()
        self.ctx.api.call.return_value = {"retcode": 0, "data": {"message_id": "40"}}

        async def roster(*args):
            started.set()
            await release.wait()
            return {str(row["id"]): row}

        async def receive(text, source, reply_to=""):
            parts = [{"type": "text", "data": text}]
            if reply_to:
                parts.insert(0, {"type": "reply", "data": {"target_message_id": reply_to}})
            message = {
                **self.event["message"],
                "message_id": source,
                "raw_message": parts,
            }
            return await asyncio.wait_for(
                self.plugin.followup(**{**self.event, "message": message}), timeout=2
            )

        with (
            patch.object(self.plugin.game, "recent_roster", side_effect=roster),
            patch("plugin.render_miao", return_value=b"rendered card") as render,
        ):
            self.assertEqual(await receive("#老婆设置刻晴", "19"), {"action": "abort"})
            self.assertEqual(await receive("#老婆", "20"), {"action": "abort"})
            await asyncio.wait_for(started.wait(), timeout=2)
            try:
                self.assertEqual(
                    await receive("#老婆说今天天气好", "21"), {"action": "continue"}
                )
                self.assertEqual(
                    await receive("#原图", "22", "99"), {"action": "continue"}
                )
                self.assertEqual(await receive("#原图", "23", "20"), {"action": "abort"})
                render.assert_not_called()
                self.ctx.api.call.assert_not_awaited()
                self.ctx.send.image.assert_not_awaited()
            finally:
                release.set()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            render.assert_called_once()
            self.assertEqual(render.call_args.args[0].values["id"], str(row["id"]))
            self.assertEqual(self.ctx.api.call.await_count, 2)
            self.ctx.send.image.assert_not_awaited()
            image = self.ctx.api.call.await_args.kwargs["params"]["message"][0]
            sent = base64.b64decode(image["data"]["file"].removeprefix("base64://"))
            self.assertEqual(len(self.plugin.chat_tools.recalls), 1)
            asset = self.plugin.cards.original_asset(target, ["40"])
            self.assertIsNotNone(asset)
            self.assertEqual(self.plugin.cards.original_asset(target, ["20"]), asset)
            self.assertEqual(
                sent,
                self.plugin.cards.gallery.read(target.account, asset),
            )

    async def test_genshin_count_and_miao_count_follow_the_setting(self):
        target = Target.read(self.event)
        uid = "100000001"
        store = self.plugin.game.store
        store.bind(target.owner, "gs", uid)
        rows = [
            {"id":str(i),"name":name,"rank_type":star,"time":"2025-04-01 10:00:00","item_type":"角色","gacha_type":"301","uid":uid}
            for i,(name,star) in enumerate([("刻晴","5"),("嘉明","4"),("嘉明","4")],1)
        ]
        store.import_records(target.owner,"gs",json.dumps({"info":{"uid":uid},"list":rows},ensure_ascii=False).encode())
        with patch.object(self.plugin,"deliver",new=AsyncMock()) as deliver:
            self.assertTrue((await self.plugin.history_command(text="#角色统计",**self.event))[0])
            deliver.assert_not_awaited()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            view=deliver.await_args.args[1]
            self.assertEqual(view.mode,"recordCount")
            banner=view.values["data"]["pool"][0]
            self.assertEqual(banner["count"],3)
            self.assertEqual([(r["name"],r["count"]) for r in banner["role"]],[("刻晴",1),("嘉明",2)])
            self.assertTrue((await self.plugin.history_command(text="#喵喵角色统计",**self.event))[0])
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertEqual(deliver.await_args.args[1].mode,"gachaStat")
            self.plugin.config.gacha_stat=True
            await self.plugin.history_command(text="#角色统计",**self.event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertEqual(deliver.await_args.args[1].mode,"gachaStat")

    async def test_all_gacha_pages_are_forwarded_once(self):
        uid = "100000001"
        records = [
            {
                "id": str(10000 + i),
                "time": f"2024-05-{1+i//24:02d} {i%24:02d}:00:00",
                "gacha_type": "301",
                "name": "刻晴",
                "item_type": "角色",
                "rank_type": "5",
            }
            for i in range(33)
        ]
        target = Target.read(self.event)
        self.plugin.game.store.import_records(
            target.owner,
            "gs",
            json.dumps({"uid": uid, "gachaLog": {"301": records}}).encode(),
        )
        self.plugin.game.store.bind(target.owner, "gs", uid)
        header = {"name": "脱敏昵称", "face": 10000042, "level": 58, "sign": "脱敏签名"}
        self.plugin.game.store.backfill_player_header("gs", uid, header)
        self.ctx.api.call.return_value = {"retcode": 0}
        with patch("plugin.render_miao", wraps=render_miao) as render:
            await self.plugin.history_command(text="#角色全部记录", **self.event)
            self.ctx.api.call.assert_not_awaited()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertEqual(render.call_count, 2)
            for rendered in render.call_args_list:
                player = rendered.args[0].values["viewData"]["face"]
                self.assertEqual((player["name"], player["level"], player["sign"]), ("脱敏昵称", 58, "脱敏签名"))
                self.assertIn("刻晴", player["face"])
        self.ctx.api.call.assert_awaited_once()
        call = self.ctx.api.call.await_args
        self.assertTrue(call.args[0].endswith("send_private_forward_msg"))
        nodes = call.kwargs["params"]["messages"]
        self.assertEqual(len(nodes), 2)
        for node in nodes:
            self.assertTrue(
                node["data"]["content"][0]["data"]["file"].startswith("base64://iVBOR")
            )

    async def test_gallery_nested_forward_and_quoted_peer(self):
        gallery = self.plugin.cards.gallery
        target = Target.read(self.event)
        image = {
            "type": "image",
            "data": {"file": "base64://" + base64.b64encode(b"fixture").decode()},
        }
        forwarded = {"type": "forward", "data": {"id": "one"}}
        self.ctx.api.call.return_value = {
            "messages": [{"type": "node", "data": {"content": [image, forwarded]}}]
        }
        self.assertEqual(
            await gallery.inputs(self.plugin, target, [forwarded], 1000), [b"fixture"]
        )
        self.assertEqual(self.ctx.api.call.await_count, 1)
        quoted = [{"type": "reply", "data": {"target_message_id": "quoted"}}]
        self.ctx.api.call.return_value = {
            "user_id": target.account,
            "target_id": "other",
            "message": [image],
        }
        self.assertEqual(await gallery.inputs(self.plugin, target, quoted, 1000), [])
        self.ctx.api.call.return_value = {
            "user_id": target.account,
            "target_id": target.user,
            "message": [image],
        }
        self.assertEqual(
            await gallery.inputs(self.plugin, target, quoted, 1000), [b"fixture"]
        )

    async def test_upload_panel_art_send_and_retrieve_original(self):
        from io import BytesIO
        from PIL import Image

        data = BytesIO()
        Image.new("RGB", (300, 500), "#113355").save(data, "PNG")
        encoded = base64.b64encode(data.getvalue()).decode()
        self.ctx.api.call.return_value = {"retcode": 0, "data": {"message_id": 555}}
        event = {**self.event, "group_id": "test"}

        def parts(text, extra=None):
            return {
                **event,
                "message": {
                    **self.event["message"],
                    "message_id": "71",
                    "raw_message": [{"type": "text", "data": text}, *(extra or [])],
                },
            }

        image = [{"type": "image", "data": encoded}]
        await self.plugin.followup(**parts("#上传刻晴面板图", image))
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("主人", self.ctx.send.text.await_args.args[0])
        self.plugin.config.owners.append("12345")
        await self.plugin.followup(**parts("#上传刻晴面板图", image))
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertIn("成功添加1张", self.ctx.send.text.await_args.args[0])
        await self.plugin.followup(**parts("#刻晴面板图列表"))
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        call = self.ctx.api.call.await_args
        self.assertTrue(call.args[0].endswith("send_group_forward_msg"))
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        self.plugin.game.store.save_avatars(
            "gs", "100000001", {str(avatar["id"]): avatar}
        )
        await self.plugin.profile_command(text="#刻晴面板100000001", **event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        await self.plugin.followup(
            **parts("#原图", [{"type": "reply", "data": {"target_message_id": "555"}}])
        )
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        original = self.ctx.api.call.await_args.kwargs["params"]["message"][0]
        self.assertEqual(original["data"]["file"], "base64://" + encoded)
        await self.plugin.followup(**parts("#删除刻晴面板图1"))
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "删除成功")

    async def test_gallery_commands_abort_before_fetch_and_keep_their_order(self):
        from io import BytesIO
        from PIL import Image

        data = BytesIO()
        Image.new("RGB", (16, 16)).save(data, "PNG")
        gallery = self.plugin.cards.gallery
        self.plugin.config.owners = ["12345"]
        target = Target.read(self.event)
        started, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def read_images(*args):
            started.set()
            await release.wait()
            return [data.getvalue()]

        async def respond(target, result):
            sent.append(result)

        async def forward(ctx, target, nodes, title):
            self.assertIn("共1张", nodes[0]["data"]["content"][0]["data"]["text"])
            self.assertEqual(nodes[1]["data"]["content"][0]["data"]["text"], "1.")
            sent.append(title)

        async def event(text):
            message = {**self.event["message"], "raw_message": [{"type": "text", "data": text}]}
            return await asyncio.wait_for(
                self.plugin.followup(**{**self.event, "message": message}), timeout=1
            )

        with (
            patch.object(gallery, "inputs", side_effect=read_images),
            patch.object(self.plugin, "deliver", side_effect=respond),
            patch("maibot_yunzai_services.gallery.send_forward", side_effect=forward),
        ):
            try:
                self.assertEqual(await event("#上传刻晴面板图"), {"action": "abort"})
                await asyncio.wait_for(started.wait(), timeout=1)
                self.assertEqual(await event("#刻晴面板图列表"), {"action": "abort"})
                self.assertEqual(await event("#删除刻晴面板图1"), {"action": "abort"})
                self.assertEqual(
                    await event("#上传不存在的测试角色面板图"), {"action": "continue"}
                )
                self.assertEqual(sent, [])
            finally:
                release.set()
            await asyncio.gather(*self.plugin.inbox_tasks.values())

        self.assertEqual(sent, ["成功添加1张刻晴面板图。", "刻晴面板图列表", "删除成功"])
        self.assertEqual(gallery.images(target.account, "gs", "10000042", "profile"), [])

    async def test_help_and_panel_send(self):
        await self.plugin.help_command(text="/help", **self.event)
        self.ctx.send.image.assert_not_called()
        await self.plugin.help_command(text="#喵喵帮助", **self.event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertTrue(self.ctx.send.image.await_args.args[0].startswith("iVBOR"))
        await self.plugin.account_command(text="#绑定100000001", **self.event)
        avatar = json.loads((FIX / "keqing.json").read_bytes())
        self.plugin.game.store.save_avatars(
            "gs", "100000001", {str(avatar["id"]): avatar}
        )
        await self.plugin.profile_command(text="#刻晴面板", **self.event)
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.image.await_count, 2)
        payload = base64.b64decode(
            self.ctx.api.call.await_args.kwargs["params"]["message"][0]["data"][
                "file"
            ].removeprefix("base64://")
        )
        self.assertEqual(struct.unpack(">II", payload[16:24]), (960, 2160))
        await self.plugin.profile_command(text="#敌人等级90", **self.event)
        self.assertIn("设置为90", self.ctx.send.text.await_args.args[0])
        self.assertFalse(re.fullmatch(PROFILE_PATTERN, "今天吃什么"))
