"""Offline SDK coverage for help, character wiki and group poke."""

import asyncio
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

import test_core
from plugin import render_miao
from yunzai.transport import Target


class HelpWikiPokeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_core.EntryTests.asyncSetUp

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    def image(self):
        payload = base64.b64decode(self.ctx.send.image.await_args.args[0])
        return Image.open(BytesIO(payload))

    async def test_help_owner_group_and_static_theme_render(self):
        plugin = self.plugin
        event = self.event | {"group_id": "100"}
        self.assertFalse((await plugin.help_command(**event, text="/help"))[0])
        plugin.config.help_background_blur = False
        self.assertTrue((await plugin.help_command(**event, text="#喵喵帮助"))[0])
        self.ctx.send.image.assert_not_awaited()
        await self.drain()
        ordinary = self.image()
        plugin.config.owners = [self.event["user_id"]]
        self.assertTrue((await plugin.help_command(**event, text="#喵喵帮助"))[0])
        await self.drain()
        owner = self.image()
        self.assertEqual(owner.width, ordinary.width)
        self.assertGreater(owner.height, ordinary.height)
        plugin.config.generic_help = True
        self.assertTrue((await plugin.help_command(**event, text="/help"))[0])
        await self.drain()
        self.assertEqual(self.image().size, owner.size)

    async def test_wiki_aliases_get_weapon_and_artifact_aggregates(self):
        plugin = self.plugin
        average = {
            "role": "心海",
            "avg_level": 89.5,
            "avg_class": 2.01,
            "c0": 23,
            "weapon": [{"name": "不灭月华", "rate": 55.5}],
            "artifacts_set": [
                {"name": "海染砗磲4", "rate": 88},
                {"name": "暂无套装", "rate": 2},
            ],
        }

        def source(_, kind):
            if kind == "cons":
                return {"result": [average]}
            return {"has_list": [{"name": "心海", "own_rate": 37.2}]}

        owner = Target.read(self.event).account
        plugin.game.store.alias("account:" + owner, "gs", "珊瑚同学", "珊瑚宫心海")
        with patch("maibot_yunzai_services.abyss_stats.get", side_effect=source) as get:
            self.assertFalse(
                (await plugin.profile_command(**self.event, text="#随便聊资料"))[0]
            )
            self.assertTrue(
                (await plugin.profile_command(**self.event, text="#珊瑚同学图鉴"))[0]
            )
            await self.drain()
            enriched = self.image()
            self.assertEqual(get.call_count, 2)
            self.assertTrue(
                (await plugin.profile_command(**self.event, text="*卡芙卡图鉴"))[0]
            )
            await self.drain()
            self.assertEqual(get.call_count, 2)
        with patch(
            "maibot_yunzai_services.abyss_stats.get", side_effect=ValueError("offline")
        ):
            self.assertTrue(
                (await plugin.profile_command(**self.event, text="#心海图鉴"))[0]
            )
            await self.drain()
            self.assertGreater(enriched.height, self.image().height)

    async def test_strict_keqing_public_wiki_constellation_and_material(self):
        plugin = self.plugin
        plugin.config.groups = ["100"]
        plugin.config.panel_pilot_require_raw_text = True
        plugin.config.private_enabled = False
        commands = ["#刻晴图鉴", "#刻晴命座", "#刻晴材料", "#刻晴突破"]
        base = {
            "YUNZAI_HELP_PILOT_GROUP": "100",
            "YUNZAI_PANEL_PILOT_ACCOUNT": "bot",
            "YUNZAI_PANEL_PILOT_COMMANDS": '["#刻晴面板"]',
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

        public_fixture = os.getenv("YUNZAI_KEQING_PUBLIC_FIXTURE")
        if public_fixture:
            folder = Path(public_fixture)
            collection = json.loads((folder / "material-post.json").read_bytes())
            material = (folder / "material-guide.jpg").read_bytes()
        else:
            url = "https://img.miyoushe.com/keqing-original-slot.jpg"
            collection = {
                "posts": [
                    {"post": {"subject": "刻晴"}, "image_list": [{}, {"url": url}]}
                ],
            }
            fixture = BytesIO()
            Image.new("RGB", (16, 20)).save(fixture, format="JPEG")
            material = fixture.getvalue()

        target = Target.read(event(commands[0]))
        self.assertFalse(plugin.game.store.bindings(target.owner, "gs"))
        with (
            patch.dict("os.environ", base),
            patch(
                "maibot_yunzai_services.abyss_stats.get",
                side_effect=ValueError("offline"),
            ) as stats,
            patch(
                "maibot_yunzai_services.strategy.api", return_value=collection
            ) as material_api,
            patch(
                "maibot_yunzai_services.strategy.read_public", return_value=material
            ) as download,
            patch("plugin.render_miao", wraps=render_miao) as renderer,
        ):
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
                                extra=[{"type": "image", "data": "fixture"}],
                            ),
                            event(
                                command,
                                marker=False,
                                extra=[{"type": "at", "data": {"qq": "other"}}],
                            ),
                        ):
                            self.assertEqual(
                                await plugin.followup(**untouched),
                                {"action": "continue"},
                            )
                        mention = event(
                            command,
                            marker=False,
                            extra=[{"type": "at", "data": {"qq": "bot"}}],
                        )
                        self.assertEqual(
                            await plugin.followup(**mention), {"action": "abort"}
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
                        await self.drain()
                        self.ctx.send.image.assert_awaited_once()
                        self.ctx.send.text.assert_not_awaited()
                        image = base64.b64decode(self.ctx.send.image.await_args.args[0])
                        if command in commands[:2]:
                            view = renderer.call_args.args[0]
                            self.assertEqual(
                                view.mode, "wiki" if command == commands[0] else "cons"
                            )
                            self.assertEqual(view.values["game"], "gs")
                            self.assertEqual(str(view.values["id"]), "10000042")
                            self.assertNotIn("average", view.values)
                            self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
                            self.assertGreater(len(image), 10_000)
                        else:
                            self.assertEqual(image, material)
                        self.ctx.send.image.reset_mock()

        self.assertEqual(stats.call_count, 2)
        self.assertEqual(renderer.call_count, 2)
        material_api.assert_called_once()
        self.assertEqual(material_api.call_args.kwargs["collection_id"], 428421)
        download.assert_called_once()
        url = collection["posts"][0]["image_list"][1]["url"]
        self.assertTrue(download.call_args.args[0].startswith(url + "?"))
        self.assertFalse(plugin.game.store.bindings(target.owner, "gs"))

    async def test_group_poke_uses_operator_and_respects_group_disable(self):
        plugin = self.plugin
        operator = self.event["user_id"]
        event = {
            **self.event,
            "user_id": "bot",
            "group_id": "100",
            "message": {
                "account_id": "bot",
                "is_notify": True,
                "message_info": {
                    "message_id": "50",
                    "additional_config": {
                        "napcat_notice_type": "notify",
                        "napcat_notice_sub_type": "poke",
                        "napcat_notice_payload": {
                            "target_id": "bot",
                            "operator_id": operator,
                        },
                    },
                },
            },
        }
        with patch.object(plugin, "_reply_to_poke", new=AsyncMock()) as render:
            self.assertEqual(await plugin.followup(**event), {"action": "abort"})
            render.assert_not_awaited()
            await self.drain()
            self.assertEqual(render.await_args.args[0].user, operator)
            self.assertEqual(render.await_args.args[1], "50")
            plugin.legacy_groups["bot"] = {"100": {"disable": ["喵喵:戳一戳"]}}
            self.assertEqual(await plugin.followup(**event), {"action": "continue"})
            render.assert_awaited_once()

    async def test_wiki_photo_prefers_standalone_permission_and_needs_no_uid(self):
        plugin = self.plugin
        target = Target.read(self.event)
        plugin.game.store.alias("account:" + target.account, "gs", "阿晴", "刻晴")
        event = self.event | {
            "group_id": "100",
            "message": self.event["message"]
            | {"raw_message": [{"type": "text", "data": "#阿晴写真"}]},
        }
        with (
            patch.object(plugin.cards, "photo", return_value=b"local-art") as photo,
            patch.object(plugin.cards, "display", new=AsyncMock()) as card,
        ):
            self.assertEqual(await plugin.followup(**event), {"action": "abort"})
            photo.assert_not_called()
            await self.drain()
            self.assertEqual(photo.call_args.args[1], ("gs", "10000042"))
            self.assertEqual(
                base64.b64decode(self.ctx.send.image.await_args.args[0]), b"local-art"
            )
            plugin.legacy_groups["bot"] = {"100": {"disable": ["喵喵:角色资料"]}}
            self.assertEqual(await plugin.followup(**event), {"action": "continue"})
            photo.assert_called_once()
            card.assert_not_awaited()
