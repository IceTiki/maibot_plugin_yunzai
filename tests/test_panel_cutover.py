"""Offline checks for the temporary TRSS panel cutover plugin."""

from __future__ import annotations

import re
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.panel_cutover import GUARD_FILENAME, render_guard, validate_panel_command
from tools import snowluma_pilot
from tools.watchdog_pilot import help_commands, prepare
from yunzai.panel_pilot import panel_commands, pilot_whitelist


class PanelCutoverTests(unittest.TestCase):
    def test_snowluma_candidate_checks_version_is_idempotent_and_restores(self):
        source = (
            b"def fake():\n"
            b"        additional_config: dict = {}\n"
            b"        if is_group_chat and group_id:\n"
            b"            pass\n"
        )
        with tempfile.TemporaryDirectory() as work:
            fixed = Path(work) / "source.py"
            patched = Path(work) / "candidate.py"
            restored = Path(work) / "restored.py"
            fixed.write_bytes(source)
            with self.assertRaisesRegex(ValueError, "未验证"):
                snowluma_pilot.write_candidate(fixed, patched)
            with patch.object(
                snowluma_pilot, "KNOWN", {hashlib.sha256(source).hexdigest()}
            ):
                snowluma_pilot.write_candidate(fixed, patched)
                snowluma_pilot.write_candidate(fixed, patched)
                self.assertIn(b"snowluma_onebot_text_only", patched.read_bytes())
                self.assertEqual(
                    snowluma_pilot.candidate(patched.read_bytes()), patched.read_bytes()
                )
                snowluma_pilot.write_candidate(patched, restored, restore=True)
                self.assertEqual(restored.read_bytes(), fixed.read_bytes())
                with self.assertRaisesRegex(ValueError, "不同"):
                    snowluma_pilot.write_candidate(fixed, fixed)

    def test_only_canonical_panel_queries_and_public_refresh_are_accepted(self) -> None:
        for command in (
            "#刻晴面板",
            "#星铁卡芙卡面板",
            "#更新面板",
            "*更新面板",
            "#刻晴伤害",
            "#刻晴圣遗物",
            "#刻晴图鉴",
            "#刻晴命座",
            "#刻晴材料",
            "#刻晴突破",
            "#甘雨伤害",
            "#神里绫华圣遗物",
            "#神里绫华图鉴",
            "#神里绫华命座",
            "#群排名最强神里绫华",
            "#米提亚圣遗物",
            "#瓦列里命座",
        ):
            validate_panel_command(command)

        for command in (
            "#删除面板",
            "#重载面板",
            "#米游社更新面板",
            "#刻晴排行",
            "#米提亚伤害",
            "#群排名最强瓦列里",
            "#派蒙图鉴",
            "#空圣遗物",
            "#星铁海瑟音命座",
            "#神里 绫华伤害",
            "#刻晴伤害2",
            "#原神刻晴圣遗物",
            "#刻晴圣遗物100000001",
            "#甘雨资料",
            "#刻晴命之座",
            "#刻晴养成材料",
            "#刻晴突破100000001",
            "#全部面板",
            "#刻晴面板123456789",
            "#刻晴面板\n",
            "#刻晴 面板",
            "#猫猫面板",
            "#刻晴');throw 1;('面板",
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                validate_panel_command(command)

        for account, group in (("*", "456"), ("123", "４５６"), ("0", "456")):
            with self.subTest(account=account, group=group), self.assertRaises(
                ValueError
            ):
                render_guard(account, group, "#刻晴面板")

    def test_runtime_whitelist_caches_valid_and_invalid_env_by_exact_value(self):
        pilot_whitelist.cache_clear()
        self.addCleanup(pilot_whitelist.cache_clear)
        entries = ["#甘雨面板", "#刻晴面板", "#甘雨面板"]
        self.assertEqual(panel_commands(entries), ("#甘雨面板", "#刻晴面板"))
        with patch("yunzai.panel_pilot.panel_commands", wraps=panel_commands) as validate:
            for _ in range(3):
                valid = pilot_whitelist('["#甘雨面板", "#刻晴面板", "#甘雨面板"]')
                self.assertEqual(valid, frozenset(entries))
                self.assertIsInstance(valid, frozenset)
                self.assertEqual(pilot_whitelist('["#刻晴面板", 2]'), frozenset())
            self.assertEqual(validate.call_count, 2)
        self.assertEqual(pilot_whitelist("#刻晴面板", legacy=True), {"#刻晴面板"})
        self.assertFalse(pilot_whitelist("#刻晴面板"))
        self.assertFalse(pilot_whitelist('{"cmd": "#刻晴面板"}'))
        self.assertFalse(pilot_whitelist('["#刻晴面板", "#米提亚伤害"]'))
        self.assertEqual(pilot_whitelist.cache_info().currsize, 4)
        self.assertFalse(pilot_whitelist("#刻晴面板"))

    def test_cli_never_replaces_existing_guard(self) -> None:
        script = Path(__file__).resolve().parents[1] / "tools" / "panel_cutover.py"
        with tempfile.TemporaryDirectory() as directory:
            args = [
                sys.executable,
                str(script),
                directory,
                "--account",
                "123",
                "--group",
                "456",
                "--command",
                "#刻晴面板",
            ]
            subprocess.run(args, check=True, capture_output=True)
            target = Path(directory) / GUARD_FILENAME
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                render_guard("123", "456", "#刻晴面板"),
            )
            target.write_text("existing guard", encoding="utf-8")
            self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
            self.assertEqual(target.read_text(encoding="utf-8"), "existing guard")

    def test_watchdog_releases_only_configured_literal_commands_in_target_group(self):
        config = {
            "rule_groups": {
                "main": [{"name": "屏蔽喵喵插件命令", "action": {"kind": "block"}}]
            },
            "routes": [{"group": ["*"], "user": ["*"], "use": ["main"]}],
        }
        commands = [
            "#刻晴面板",
            "*更新面板",
            "#刻晴伤害",
            "#刻晴圣遗物",
            "#刻晴图鉴",
            "#刻晴命座",
            "#刻晴材料",
            "#刻晴突破",
        ]
        candidate = prepare(config, "456", help_commands() + commands)
        route, original = candidate["routes"]
        self.assertEqual(route["group"], ["456"])
        self.assertEqual(original, config["routes"][0])
        rule = candidate["rule_groups"][route["use"][0]][0]
        pattern = re.compile(rule["condition"][0]["pattern"])
        for command in (*commands, "#喵喵帮助"):
            self.assertIsNotNone(pattern.search(command))
        for command in (
            "#甘雨面板",
            "#更新面板",
            "你好",
            "*更新面板\n",
            "@机器人 #刻晴伤害",
            "#刻晴圣遗物 [图片]",
            "#刻晴伤害2",
        ):
            self.assertIsNone(pattern.search(command))

    def test_watchdog_updates_its_own_pilot_without_rebuilding_rules_or_routes(self):
        from copy import deepcopy
        import tomllib

        import tomlkit

        source = {
            "rule_groups": {
                "main": [
                    {"name": "群管", "action": {"kind": "block"}},
                    {"name": "屏蔽喵喵插件命令", "action": {"kind": "block"}},
                    {"name": "普通聊天", "action": {"kind": "context"}},
                ],
                "custom": [{"name": "免打扰", "action": {"kind": "block"}}],
            },
            "routes": [
                {"group": ["999"], "user": ["*"], "use": ["custom"]},
                {"group": ["*"], "user": ["*"], "use": ["main"]},
            ],
        }
        old = prepare(source, "456", help_commands() + ["#刻晴面板"])
        old = prepare(old, "789", ["#甘雨面板"])
        original = deepcopy(old)
        pilot = "main_yunzai_456"
        original["rule_groups"][pilot].insert(2, source["rule_groups"]["custom"][0])
        condition = original["rule_groups"][pilot][1]["condition"][0]
        condition["pattern"] = "^" + condition["pattern"][2:-2] + "$"
        candidate = prepare(original, "456", ["#更新面板", "#牌|示例\\"])
        pattern = candidate["rule_groups"][pilot][1]["condition"][0]["pattern"]
        self.assertEqual(prepare(candidate, "456", ["#牌|示例\\", "#更新面板"]), candidate)
        for cmd in [*help_commands(), "#刻晴面板", "#更新面板", "#牌|示例\\"]:
            self.assertIsNotNone(re.fullmatch(pattern, cmd))
        for cmd in ("#更新面板 ", "#更新面板\n", "#牌", "示例\\", "#甘雨面板"):
            self.assertIsNone(re.fullmatch(pattern, cmd))
        candidate["rule_groups"][pilot][1] = original["rule_groups"][pilot][1]
        self.assertEqual(candidate, original)

        tool = Path(__file__).resolve().parents[1] / "tools/watchdog_pilot.py"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            current, output, repeat = [root / name for name in ("current.toml", "out.toml", "again.toml")]
            raw = "# 用户说明仍保留\n" + tomlkit.dumps(original)
            current.write_text(raw, encoding="utf-8")
            args = ["--group", "456", "--command", "#更新面板"]
            for src, dest in ((current, output), (output, repeat)):
                subprocess.run(
                    [sys.executable, str(tool), str(src), str(dest), *args],
                    capture_output=True,
                    check=True,
                )
            text = output.read_text(encoding="utf-8")
            self.assertIn("# 用户说明仍保留", text)
            self.assertEqual(text, repeat.read_text(encoding="utf-8"))
            self.assertEqual(current.read_text(encoding="utf-8"), raw)
            self.assertEqual(tomllib.loads(text), prepare(original, "456", ["#更新面板"]))

    def test_watchdog_rejects_unrecognized_existing_pilot_group(self):
        from copy import deepcopy

        source = {
            "rule_groups": {
                "main": [{"name": "屏蔽喵喵插件命令", "action": {"kind": "block"}}]
            },
            "routes": [{"group": ["*"], "user": ["*"], "use": ["main"]}],
        }
        pilot = "main_yunzai_456"
        existing = prepare(source, "456", ["#刻晴面板"])
        collision = deepcopy(source)
        collision["rule_groups"][pilot] = source["rule_groups"]["main"]
        wildcard = deepcopy(existing)
        wildcard["routes"][0]["group"] = ["*"]
        regex = deepcopy(existing)
        regex["rule_groups"][pilot][0]["condition"][0]["pattern"] = r"\A(?:#.*)\Z"
        for config in (collision, wildcard, regex):
            with self.assertRaises(ValueError):
                prepare(config, "456", ["#更新面板"])

    @unittest.skipUnless(
        shutil.which("node"), "Node.js is required to execute the guard"
    )
    def test_guard_matches_only_the_target_plain_text(self) -> None:
        checks = """
import assert from "node:assert/strict"

globalThis.plugin = class {
  constructor (options) { Object.assign(this, options) }
}
const { default: Plugin } = await import("./plugins/example/maibot_panel_cutover.js")
const guard = new Plugin()
const text = value => ({ type: "text", text: value })
const target = {
  post_type: "message", message_type: "group", self_id: 123, group_id: 456,
  message: [text("#刻晴面板")],
}
assert.equal(guard.event, "message.group")
assert.ok(guard.priority < 0)
assert.equal(guard.accept(target), "return")
assert.equal(guard.accept({ ...target, message: [text("#刻晴"), text("面板")] }), "return")
assert.equal(guard.accept({ ...target, message: [text("*更新面板")] }), "return")
for (const command of ["#刻晴伤害", "#刻晴圣遗物", "#刻晴图鉴", "#刻晴命座", "#刻晴材料", "#刻晴突破"]) {
  assert.equal(guard.accept({ ...target, message: [text(command)] }), "return")
  assert.equal(guard.accept({ ...target, group_id: 457, message: [text(command)] }), undefined)
  assert.equal(guard.accept({ ...target, message: [{ type: "at", qq: 123 }, text(command)] }), undefined)
  assert.equal(guard.accept({ ...target, message: [text(command), { type: "image" }] }), undefined)
}
for (const change of [
  { self_id: 124 }, { group_id: 457 }, { user_id: 123 },
  { message_type: "private" }, { post_type: "notice" },
  { message: [text("#刻晴面板 ")] }, { message: [text("#甘雨伤害")] },
  { message: [text("#更新面板")] },
  { message: [{ type: "at", qq: 123 }, text("*更新面板")] },
  { message: [text("#刻晴面板\\n")] }, { message: [] }, { message: "#刻晴面板" },
  { message: [text("#刻晴面板"), { type: "image" }] },
  { message: [{ type: "at", qq: 123 }, text("#刻晴面板")] },
  { message: [{ type: "reply", id: 7 }, text("#刻晴面板")] },
  { message: [{ type: "forward", content: [text("#刻晴面板")] }] },
  { message: [text("#刻晴面板"), { type: "file" }] },
]) assert.equal(guard.accept({ ...target, msg: "#刻晴面板", ...change }), undefined)
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugins = root / "plugins" / "example"
            plugins.mkdir(parents=True)
            (root / "package.json").write_text('{"type": "module"}', encoding="utf-8")
            (plugins / GUARD_FILENAME).write_text(
                render_guard(
                    "123",
                    "456",
                    [
                        "#刻晴面板",
                        "*更新面板",
                        "#刻晴伤害",
                        "#刻晴圣遗物",
                        "#刻晴图鉴",
                        "#刻晴命座",
                        "#刻晴材料",
                        "#刻晴突破",
                    ],
                ),
                encoding="utf-8",
            )
            subprocess.run(
                ["node", "--input-type=module"],
                input=checks,
                encoding="utf-8",
                cwd=root,
                check=True,
            )
