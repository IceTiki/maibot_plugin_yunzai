"""Replay TRSS daily bot counter keys without reading chats or connecting to Valkey."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from migrate import migrate
from tools.export_ranks import export_status
from yunzai.status import Status, StatusReport
from yunzai.store import Store
from yunzai.transport import Target


class StatusHistoryTests(unittest.TestCase):
    def test_export_import_replay_and_account_isolation(self):
        account = "12345"
        receive = "Yz:count:receive:msg:bot:12345:2026:11:20"
        send = "Yz:count:send:msg:bot:12345:2026:11:20"
        values = {receive: "8", send: "5"}

        def query(cli, command, *args):
            if command == "--scan":
                direction = args[-1].split(":")[2]
                assert ":msg:bot:12345:" in args[-1]
                key = receive if direction == "receive" else send
                return [
                    key,
                    key,
                    key[:-2] + "21",
                    "Yz:count:receive:msg:user:12345:2026:11:20",
                ]
            self.assertEqual(command, "MGET")
            return [values[key] for key in args]

        with patch("tools.export_ranks.query", side_effect=query):
            snapshot = export_status(["valkey-cli"], account, "2026-11-21")
        self.assertEqual(snapshot["days"], {"2026-11-20": {"received": 8, "sent": 5}})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "PlayerData").mkdir()
            store = Store(root / "game.sqlite")
            service = Status(store)
            target = Target("qq", account, "54321", "", "", "")
            service.record(target, "receive", ["text"])
            path = root / "status.json"

            def do_import(data):
                path.write_text(json.dumps(data), encoding="utf-8")
                return migrate(root, account, store, status_snapshot=path)[
                    "旧端状态统计变更天数"
                ]

            self.assertEqual(do_import(snapshot), 1)
            self.assertEqual(do_import(snapshot), 0)
            self.assertEqual(
                do_import(
                    {**snapshot, "days": {"2026-11-20": {"received": 9, "sent": 3}}}
                ),
                1,
            )
            with self.assertRaises(ValueError):
                migrate(root, "98765", store, status_snapshot=path)
            owner = service.report(target, "#统计 机器人 12345", True).messages[0]
            self.assertIn("总计 ------- 收 1 发 0（旧端事件 9，发送尝试 5）", owner)
            self.assertNotIn("旧端事件", service.report(target, "#统计", False))
            self.assertNotIn(
                "旧端事件", service.report(target, "#统计 用户 54321", True).messages[0]
            )


class StatusSelectorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "stats.sqlite")
        self.status = Status(self.store)
        self.event = Target("qq", "12345", "11111", "88888", "", "")

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 12, 0, tzinfo=tz)

        fixed_clock = patch("yunzai.status.datetime", FrozenDateTime)
        fixed_clock.start()
        self.addCleanup(fixed_clock.stop)
        seeds = [
            ("12345", "2026-01-02", "11111", "88888", "text", 1, 0),
            ("12345", "2026-01-02", "11111", "77777", "image", 1, 0),
            ("12345", "2026-01-02", "22222", "88888", "image", 0, 1),
            ("12345", "2025-12-30", "22222", "", "image", 1, 0),
            ("98765", "2026-01-02", "11111", "88888", "text", 1, 0),
        ]
        with self.store.connection(True) as db:
            db.executemany("INSERT INTO message_counts VALUES(?,?,?,?,?,?,?)", seeds)
            db.executemany(
                "INSERT INTO message_counts VALUES(?,?,?,?, 'msg',?,?)",
                (row[:4] + row[5:] for row in seeds),
            )

    def test_owner_default_uses_original_sections_and_cross_year_anchor(self):
        self.status.load_time = 1.23
        self.status.started = 0
        self.status.observed["12345"] = 7186
        with (
            patch("yunzai.status._memory", return_value=4.0),
            patch("yunzai.status.time.monotonic", return_value=7250),
            patch("yunzai.status._version", return_value="fixture"),
        ):
            report = self.status.report(self.event, "#状态", True)
        self.assertIsInstance(report, StatusReport)
        self.assertEqual(len(report.messages), 2)
        first, second = report.messages
        self.assertIn("插件运行时间：2时50秒\n宿主进程内存：4.00MB", first)
        self.assertIn("本插件首次观察至今：1分4秒 12345", first)
        self.assertIn("插件加载用时\n1秒230毫秒 麦麦云崽 vfixture", second)
        self.assertIn("消息统计\n2026-01-02 - 收 2 发 1", first)
        self.assertIn("用户量\n2026-01-02 - 收 1 发 1", first)
        self.assertIn("群量\n2026-01-02 - 收 2 发 1", first)
        self.assertIn("2025-12 ---- 收 1 发 0\n2025 ------- 收 1 发 0", first)
        self.assertIn("总计 ------- 收 3 发 1", first)
        self.assertNotIn("98765", first)

    def test_ordinary_and_group_owner_see_only_self_and_current_group(self):
        permissions = "#统计 用户 22222 群 77777 消息 image 日期 02"
        actual = self.status.report(self.event, permissions, False)
        self.assertIn("消息统计\n\n用户 11111\n2026-01-02 - 收 2 发 0", actual)
        self.assertIn("群 88888\n2026-01-02 - 收 1 发 1", actual)
        self.assertNotIn("用户量", actual)
        self.assertNotIn("宿主进程", actual)
        self.assertNotIn("99999", actual)
        private = Target("qq", "12345", "11111", "", "", "")
        self.assertNotIn("群 88888", self.status.report(private, permissions, False))

    def test_owner_combines_independent_selectors_and_dates(self):
        for date in ("02", "01/02", "2026-01-02"):
            with self.subTest(date=date):
                report = self.status.report(
                    self.event,
                    f"#统计 用户 11111 群 88888 机器人 12345 消息 image 日期 {date}",
                    True,
                )
                self.assertIn(
                    "image 消息统计\n\n机器人 12345\n2026-01-02 - 收 1 发 1"
                    "\n\n用户 11111\n2026-01-02 - 收 1 发 0"
                    "\n\n群 88888\n2026-01-02 - 收 0 发 1",
                    report.messages[0],
                )
                self.assertNotIn("总计", report.messages[0])
        other = self.status.report(self.event, "#统计 机器人 98765 日期 02", True)
        self.assertIn("机器人 98765\n2026-01-02 - 收 0 发 0", other.messages[0])

    def test_invalid_length_replies_then_forwards_and_impossible_date_reads_zero(self):
        report = self.status.report(self.event, "#统计 日期 20x26x1", True)
        self.assertEqual(report.notice, "日期格式错误：20261")
        self.assertNotIn("消息统计", report.messages[0])
        valid_shape = self.status.report(self.event, "#统计 日期 2026-02-31", True)
        self.assertEqual(valid_shape.notice, "")
        self.assertIn("2026-02-31 - 收 0 发 0", valid_shape.messages[0])
