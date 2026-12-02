"""Static legacy help, numeric zero values and known original-image expiry."""

import asyncio
import base64
from io import BytesIO
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from PIL import Image, ImageChops

import test_core
from yunzai.transport import Target


class HelpStaticConfigTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_core.EntryTests.asyncSetUp

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    def help_probe(self, root, **input):
        program = """
import {helpView} from './engine/help-view.mjs'
const [root, options] = process.argv.slice(1)
console.log(JSON.stringify(helpView(JSON.parse(options), root)))
"""
        return json.loads(
            subprocess.run(
                [
                    "node",
                    "--input-type=module",
                    "-e",
                    program,
                    str(root),
                    json.dumps(input),
                ],
                capture_output=True,
                check=True,
                timeout=10,
            ).stdout
        )

    async def test_static_legacy_help_menus_and_theme_without_script_evaluation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "resources"
            theme = root / "help/theme/night"
            theme.mkdir(parents=True)
            (theme / "main.png").write_bytes(b"fixture")
            (theme / "config.js").write_text(
                "export const style = { contBgColor: 'rgba(1,2,3,.6)' }",
                encoding="utf8",
            )
            (root / "help/help-list.js").write_text(
                """// older files exported the menu as helpCfg
export const helpCfg = [
  { group: '公开', list: [{ icon: 1, title: '#帮助', desc: '合成示例' }] },
  { group: '主人', auth: 'master', list: [{ title: '#设置' }] },
]""",
                encoding="utf8",
            )
            path = Path(tmp) / "config/help.js"
            path.parent.mkdir()
            path.write_text(
                """export const helpCfg = {
                    title: '自定义帮助', theme: ['night'], colCount: 4,
                    bgBlur: false, fontColor: '#fff',
                }""",
                encoding="utf8",
            )
            public = self.help_probe(root)
            owner = self.help_probe(
                root, owner=True, colCount=3, helpOverrides=["colCount"]
            )
            self.assertEqual(public["helpCfg"]["title"], "自定义帮助")
            self.assertEqual([g["group"] for g in public["helpGroup"]], ["公开"])
            self.assertEqual([g["group"] for g in owner["helpGroup"]], ["公开", "主人"])
            self.assertEqual((public["colCount"], owner["colCount"]), (4, 3))
            for fragment in (
                "night/main.png",
                "rgba(1,2,3,.6)",
                "backdrop-filter:none",
            ):
                self.assertIn(fragment, public["style"])
            path.write_text(
                "export const helpCfg = { title: (() => { throw Error('bad') })() }",
                encoding="utf8",
            )
            self.assertEqual(self.help_probe(root)["helpCfg"]["title"], "喵喵帮助")

    async def test_all_numeric_zeroes_match_pinned_defaults_or_clamps(self):
        names = {
            "渲染": ("render_scale", 100),
            "排行人数": ("rank_number", 15),
            "圣遗物数量": ("artis_number", 28),
            "限制": ("group_rank_limit", 1),
            "幻想数据库": ("role_char_info_source", 1),
            "原图": ("original_pic", 0),
            "逗号": ("comma_group", 3),
        }
        for alias, (field, expected) in names.items():
            with self.subTest(alias=alias):
                view = self.plugin.admin.command(
                    self.plugin.config, f"喵喵设置{alias}0", True
                )
                self.assertEqual(view.values["cfg"][field], expected)

    async def test_sdk_renders_explicit_static_json_help(self):
        event = self.event | {"group_id": "100"}
        self.assertTrue((await self.plugin.help_command(**event, text="#喵喵帮助"))[0])
        await self.drain()
        default = Image.open(
            BytesIO(base64.b64decode(self.ctx.send.image.await_args.args[0]))
        )
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "operator-help.json"
            file.write_text(
                json.dumps(
                    {
                        "helpCfg": {"title": "本地帮助", "fontColor": "#fff"},
                        "helpList": [
                            {"group": "公开菜单", "list": [{"title": "#合成指令"}]}
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf8",
            )
            self.plugin.config.help_config_path = str(file)
            self.assertTrue(
                (await self.plugin.help_command(**event, text="#喵喵帮助"))[0]
            )
            await self.drain()
            current = Image.open(
                BytesIO(base64.b64decode(self.ctx.send.image.await_args.args[0]))
            )
        self.assertEqual(default.width, current.width)
        self.assertLess(current.height, default.height)

    async def test_unknown_original_passes_but_known_expired_or_lost_returns_hint(self):
        cards = self.plugin.cards
        target = Target.read(self.event)

        async def send(reply_to):
            event = self.event | {
                "message": self.event["message"]
                | {
                    "raw_message": [
                        {"type": "reply", "data": {"id": reply_to}},
                        {"type": "text", "data": "#原图"},
                    ]
                }
            }
            return await self.plugin.followup(**event)

        cards.remember(target, ["101", "102"], "user-gallery/missing.png")
        with cards.store.connection(True) as db:
            db.execute(
                "UPDATE originals SET expires=? WHERE message='101'",
                (int(time.time()) - 5,),
            )
        cards.remember(target, ["103"], "user-gallery/another.png")
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            self.assertEqual(await send("999"), {"action": "continue"})
            for ref in ("101", "102"):
                self.assertEqual(await send(ref), {"action": "abort"})
                await self.drain()
            self.assertEqual(
                [call.args[1] for call in deliver.await_args_list],
                ["消息太过久远了，俺也忘了原图是啥了，下次早点来吧~"] * 2,
            )
