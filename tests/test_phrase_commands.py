"""Synthetic SDK replay of the deployed TRSS phrase commands."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import create_plugin


class PhraseCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.ctx = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        self.ctx.api.call = AsyncMock(return_value={"retcode": 0})
        self.ctx.send.text = AsyncMock()
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)

    @staticmethod
    def event(text, group="81001", user="90002", parts=None):
        return {
            "platform": "qq",
            "user_id": user,
            "group_id": group,
            "stream_id": "synthetic",
            "message": {
                "account_id": "90001",
                "raw_message": parts or [{"type": "text", "data": text}],
            },
        }

    async def receive(self, text, group="81001", user="90002", parts=None):
        return await self.plugin.followup(**self.event(text, group, user, parts))

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    def insert(self, scope, key, *values):
        with self.plugin.game.store.connection(True) as db:
            db.executemany(
                "INSERT INTO phrases(account,grp,word,parts) VALUES(?,?,?,?)",
                [
                    (
                        "90001",
                        scope,
                        key,
                        json.dumps([{"type": "text", "data": {"text": v}}]),
                    )
                    for v in values
                ],
            )

    async def test_cross_private_draft_keeps_group_and_media_order(self):
        self.assertEqual(await self.receive("＃添加口令"), {"action": "abort"})
        self.assertEqual(
            await self.receive("邻群文字", group="81002"), {"action": "continue"}
        )
        self.assertEqual(
            await self.receive("别人文字", user="90003"), {"action": "continue"}
        )
        pieces = [
            {"type": "text", "data": "开头"},
            {"type": "image", "binary_data_base64": "aW1hZ2U="},
            {"type": "text", "data": "结尾"},
        ]
        self.assertEqual(
            await self.receive("开头结尾", group="", parts=pieces), {"action": "abort"}
        )
        await self.receive("完成，#结束添加")
        await self.drain()
        self.assertEqual(self.ctx.send.text.await_args.args[0], "添加成功：口令")
        self.assertEqual(
            await self.receive("口令", group="81002"), {"action": "continue"}
        )
        self.assertEqual(await self.receive("口令"), {"action": "abort"})
        await self.drain()
        replay = self.ctx.api.call.await_args.kwargs["params"]["message"]
        self.assertEqual(
            replay,
            [
                {"type": "text", "data": {"text": "开头"}},
                {"type": "image", "data": {"file": "base64://aW1hZ2U="}},
                {"type": "text", "data": {"text": "结尾"}},
            ],
        )

    async def test_lookup_and_numbered_delete_continue_to_the_longer_root(self):
        self.insert("81001", "线", "short")
        self.insert("81001", "线1", "first", "second")
        self.insert("global", "线1", "third")
        self.insert("81001", "线4", "literal")
        for key, expected in (
            ("线4", "literal"),
            ("线12", "second"),
            ("线13", "third"),
        ):
            with self.subTest(key=key):
                self.assertEqual(await self.receive(key), {"action": "abort"})
                await self.drain()
                replay = self.ctx.api.call.await_args.kwargs["params"]["message"]
                self.assertEqual(replay[0]["data"]["text"], expected)
        self.assertEqual(await self.receive("#删除线12"), {"action": "abort"})
        await self.drain()
        self.assertEqual(self.ctx.send.text.await_args.args[0], "删除成功：线1(2)")
        self.assertEqual(await self.receive("线12"), {"action": "abort"})
        await self.drain()
        self.assertEqual(
            self.ctx.api.call.await_args.kwargs["params"]["message"][0]["data"]["text"],
            "third",
        )

    async def test_list_uses_reversed_original_numbering_and_forward_nodes(self):
        for number in range(1, 102):
            self.insert("81001", f"短语{number:03d}", "payload")
        self.assertEqual(await self.receive("#消息列表2"), {"action": "abort"})
        await self.drain()
        payload = self.ctx.api.call.await_args.kwargs["params"]
        nodes = payload["messages"]
        self.assertEqual(
            [node["data"]["content"][0]["data"]["text"] for node in nodes],
            [
                "消息列表：第2页，共101条",
                "1. 短语001(1)",
                "更多内容请翻页查看\n如：#消息列表3",
            ],
        )
        self.assertEqual(await self.receive("#词条没有这个"), {"action": "continue"})

    async def test_draft_timeout_replies_to_the_origin_and_stops_capture(self):
        self.assertEqual(await self.receive("#添加限时"), {"action": "abort"})
        async_tasks = self.plugin.chat_tools.phrase_timeouts
        key, task = next(iter(async_tasks.items()))
        self.plugin.chat_tools.drafts[key].expires = 0
        await asyncio.wait_for(task, 1)
        self.assertEqual(self.ctx.send.text.await_args.args[0], "操作超时已取消")
        self.assertEqual(await self.receive("不再保存"), {"action": "continue"})

    async def test_private_alias_and_media_do_not_match_plain_keyword(self):
        self.insert("81001", "口令", "group")
        await self.receive("无关群消息")
        with patch.object(
            self.plugin, "group_options", return_value={"botAlias": ["麦麦"]}
        ):
            self.assertEqual(
                await self.receive("麦麦口令", group=""), {"action": "abort"}
            )
            await self.drain()
            self.assertEqual(
                self.ctx.api.call.await_args.kwargs["params"]["message"][0]["data"][
                    "text"
                ],
                "group",
            )
            self.ctx.api.call.reset_mock()
            mixed = [
                {"type": "text", "data": "口令"},
                {"type": "image", "binary_data_base64": "aW1hZ2U="},
            ]
            self.assertEqual(
                await self.receive("口令", parts=mixed), {"action": "continue"}
            )
            self.ctx.api.call.assert_not_awaited()

    async def test_saved_phrase_aborts_before_slow_send_and_keeps_group_order(self):
        self.insert("81001", "首条词条", "first")
        self.insert("81001", "次条词条", "second")
        self.insert("81002", "邻群词条", "outside")
        started, release, independent = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sends = []

        async def send(action, *, params):
            self.assertTrue(action.endswith("group.send_group_msg"))
            text = params["message"][-1]["data"]["text"]
            sends.append((params["group_id"], text))
            if text == "first":
                started.set()
                await release.wait()
            if text == "outside":
                independent.set()
            if text == "second":
                return {"retcode": 1}
            return {"retcode": 0}

        self.ctx.api.call.side_effect = send
        try:
            self.assertEqual(await asyncio.wait_for(self.receive("首条词条"), 1), {"action": "abort"})
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(await asyncio.wait_for(self.receive("次条词条"), 1), {"action": "abort"})
            self.assertEqual(await self.receive("普通聊天"), {"action": "continue"})
            self.assertEqual(await self.receive("次条词条", group="81002"), {"action": "continue"})
            self.assertEqual(await self.receive("邻群词条", group="81002"), {"action": "abort"})
            await asyncio.wait_for(independent.wait(), 1)
            self.assertEqual(sends, [("81001", "first"), ("81002", "outside")])
        finally:
            release.set()
            await asyncio.wait_for(self.drain(), 2)
        self.assertEqual(sends, [("81001", "first"), ("81002", "outside"), ("81001", "second")])
        self.ctx.send.text.assert_awaited_once_with("QQ 投递失败", "synthetic")

    async def test_private_admin_permission_uses_the_recent_group(self):
        await self.receive("记录群上下文")
        with patch.object(
            self.plugin, "group_options", return_value={"addLimit": 1, "addPrivate": 1}
        ):
            self.ctx.api.call.return_value = {"retcode": 1}
            self.assertEqual(
                await self.receive("#添加管理员词条", group=""), {"action": "abort"}
            )
            await self.drain()
            self.assertEqual(
                self.ctx.send.text.await_args.args[0],
                "无法确认管理员权限，请在群内操作",
            )
            self.ctx.api.call.return_value = {"retcode": 0, "data": {"role": "admin"}}
            self.assertEqual(
                await self.receive("#添加管理员词条", group=""), {"action": "abort"}
            )
            self.assertTrue(
                self.ctx.api.call.await_args.args[0].endswith("get_group_member_info")
            )
            self.assertEqual(self.ctx.api.call.await_args.kwargs["group_id"], "81001")
            await self.drain()
            self.assertIn("#结束添加", self.ctx.send.text.await_args.args[0])

    async def test_add_prompt_quotes_and_mentions_the_original_group_sender(self):
        event = self.event("#添加口令")
        event["message"]["message_id"] = "-620001"
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        await self.drain()
        self.ctx.api.call.assert_awaited_once()
        call = self.ctx.api.call.await_args
        self.assertTrue(call.args[0].endswith("send_group_msg"))
        self.assertEqual(
            call.kwargs["params"]["message"],
            [
                {"type": "reply", "data": {"id": "-620001"}},
                {"type": "at", "data": {"qq": "90002"}},
                {
                    "type": "text",
                    "data": {"text": "请发送添加内容，完成后发送#结束添加"},
                },
            ],
        )

    async def test_phrase_controls_clear_draft_before_slow_prompt_finishes(self):
        for command, value, confirmation in (
            ("#取消", "未保存", "已取消"),
            ("#结束添加", "", "添加错误：没有添加内容"),
            ("#结束添加", "连续输入", "添加成功：口令"),
        ):
            with self.subTest(confirmation=confirmation):
                prompt_started, release = asyncio.Event(), asyncio.Event()

                async def send_prompt(*args, **kwargs):
                    prompt_started.set()
                    await release.wait()
                    return {"retcode": 0}

                self.ctx.api.call.side_effect = send_prompt
                self.ctx.send.text.reset_mock()
                start = self.event("#添加口令")
                start["message"]["message_id"] = "-620001"
                try:
                    self.assertEqual(
                        await asyncio.wait_for(self.plugin.followup(**start), 1),
                        {"action": "abort"},
                    )
                    timeout = next(iter(self.plugin.chat_tools.phrase_timeouts.values()))
                    await asyncio.wait_for(prompt_started.wait(), 1)
                    if value:
                        self.assertEqual(await self.receive(value), {"action": "abort"})
                    finish = self.event(command, group="")
                    finish["stream_id"] = "private-finish"
                    self.assertEqual(
                        await asyncio.wait_for(self.plugin.followup(**finish), 1),
                        {"action": "abort"},
                    )
                    self.assertFalse(self.plugin.chat_tools.drafts)
                    self.assertFalse(self.plugin.chat_tools.phrase_timeouts)
                    await asyncio.gather(timeout, return_exceptions=True)
                    self.assertTrue(timeout.cancelled())
                    self.assertEqual(await self.receive("后续普通聊天"), {"action": "continue"})
                    self.ctx.send.text.assert_not_awaited()
                finally:
                    release.set()
                    await asyncio.wait_for(self.drain(), 2)
                self.ctx.send.text.assert_awaited_once_with(confirmation, "private-finish")

    async def test_pending_admin_permission_does_not_open_a_draft(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def check_permission(*args, **kwargs):
            started.set()
            await release.wait()
            return {"role": "member"}

        self.ctx.api.call.side_effect = check_permission
        with patch.object(self.plugin, "group_options", return_value={"addLimit": 1}):
            pending = asyncio.create_task(self.receive("#添加口令"))
            try:
                await asyncio.wait_for(started.wait(), 1)
                self.assertFalse(self.plugin.chat_tools.drafts)
                self.assertEqual(await self.receive("权限未确认时的聊天"), {"action": "continue"})
            finally:
                release.set()
                self.assertEqual(await asyncio.wait_for(pending, 1), {"action": "abort"})
            await self.drain()
        self.ctx.send.text.assert_awaited_once_with("暂无权限，只有管理员才能操作", "synthetic")
        self.assertFalse(self.plugin.chat_tools.drafts)

    async def test_finish_clears_draft_while_rechecking_group_permission(self):
        self.ctx.api.call.return_value = {"role": "admin"}
        started, release = asyncio.Event(), asyncio.Event()

        async def recheck(*args, **kwargs):
            self.assertEqual(kwargs["group_id"], "81001")
            started.set()
            await release.wait()
            return {"role": "member"}

        with patch.object(self.plugin, "group_options", return_value={"addLimit": 1}):
            self.assertEqual(await self.receive("#添加口令"), {"action": "abort"})
            await self.drain()
            self.ctx.send.text.reset_mock()
            self.assertEqual(await self.receive("内容"), {"action": "abort"})
            self.ctx.api.call.side_effect = recheck
            pending = asyncio.create_task(self.receive("#结束添加", group=""))
            try:
                await asyncio.wait_for(started.wait(), 1)
                self.assertFalse(self.plugin.chat_tools.drafts)
                self.assertFalse(self.plugin.chat_tools.phrase_timeouts)
                self.assertEqual(await self.receive("权限复核期间的聊天"), {"action": "continue"})
            finally:
                release.set()
                self.assertEqual(await asyncio.wait_for(pending, 1), {"action": "abort"})
            await self.drain()
        self.ctx.send.text.assert_awaited_once_with("暂无权限，只有管理员才能操作", "synthetic")
        self.assertEqual(await self.receive("口令"), {"action": "continue"})

    async def test_legacy_keyword_order_preserves_the_slot_until_complete_deletion(
        self,
    ):
        self.insert("81001", "较早", "one")
        self.insert("81001", "较晚", "two")
        self.insert("81001", "较早", "three")

        async def body():
            self.assertEqual(await self.receive("#词条列表"), {"action": "abort"})
            await self.drain()
            nodes = self.ctx.api.call.await_args.kwargs["params"]["messages"]
            return nodes[1]["data"]["content"][0]["data"]["text"]

        self.assertEqual(await body(), "2. 较晚(1)\n1. 较早(2)")
        await self.receive("#删除较早1")
        self.assertEqual(await body(), "2. 较晚(1)\n1. 较早(1)")
        await self.receive("#删除较早")
        await self.receive("#添加较早")
        await self.receive("重新添加")
        await self.receive("#结束添加")
        self.assertEqual(await body(), "2. 较早(1)\n1. 较晚(1)")

    async def test_list_delete_denial_and_oversize_replies_share_group_queue(self):
        self.insert("81001", "旧词条", "payload")
        started, release = asyncio.Event(), asyncio.Event()

        async def forward(action, **kwargs):
            self.assertTrue(action.endswith("message.send_group_forward_msg"))
            started.set()
            await release.wait()
            return {"retcode": 0}

        self.ctx.api.call.side_effect = forward
        try:
            self.assertEqual(
                await asyncio.wait_for(self.receive("#词条列表"), 1), {"action": "abort"}
            )
            await asyncio.wait_for(started.wait(), 1)
            for command in ("#删除旧词条", "#全局删除其他词条", "#添加新词条"):
                self.assertEqual(
                    await asyncio.wait_for(self.receive(command), 1), {"action": "abort"}
                )
            draft = next(iter(self.plugin.chat_tools.drafts.values()))
            draft.parts = [{"type": "text", "data": {"text": "合成"}}] * 128
            self.assertEqual(
                await asyncio.wait_for(self.receive("超过段数"), 1), {"action": "abort"}
            )
            self.assertEqual(len(draft.parts), 128)
            self.assertEqual(await self.receive("#取消"), {"action": "abort"})
            self.assertEqual(await self.receive("旧词条"), {"action": "continue"})
            self.ctx.send.text.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(self.drain(), 2)
        self.ctx.api.call.assert_awaited_once()
        self.assertEqual(
            [sent.args[0] for sent in self.ctx.send.text.await_args_list],
            [
                "删除成功：旧词条",
                "暂无权限，只有主人才能操作",
                "请发送添加内容，完成后发送#结束添加",
                "本词条内容过多，请结束添加或取消",
                "已取消",
            ],
        )

    async def test_failed_phrase_list_keeps_existing_user_error(self):
        self.insert("81001", "旧词条", "payload")
        self.ctx.api.call.return_value = {"retcode": 1200}
        self.assertEqual(await self.receive("#词条列表"), {"action": "abort"})
        await self.drain()
        self.ctx.api.call.assert_awaited_once()
        self.ctx.send.text.assert_awaited_once_with("QQ 消息操作失败", "synthetic")

    async def test_scoped_pilot_sdk_round_trip(self):
        from maibot_yunzai_services import phrase_pilot as trial
        from maibot_yunzai_services.transport import Target

        async def receive(text, group="81001", user="90002", parts=None, account="90001"):
            event = self.event(text, group, user, parts)
            event["message"].update(
                account_id=account,
                processed_plain_text=text,
                message_info={"additional_config": {"snowluma_onebot_text_only": True}},
            )
            result = (await self.plugin.followup(**event))["action"]
            await self.drain()
            return result

        def stored():
            with self.plugin.game.store.connection() as db:
                return db.execute("SELECT grp, word, parts FROM phrases").fetchall()

        self.plugin.config.help_pilot = True
        self.plugin.config.panel_pilot_require_raw_text = True
        self.plugin.config.groups = ["81001"]
        self.plugin.config.owners = ["90002"]
        gate = self.ctx.paths.data_dir / "active"
        gate.write_bytes(f"{trial.TOKEN} {trial.MAX_EXPIRY}\n".encode("ascii"))
        with patch.object(trial, "GATE_PATH", gate), patch.object(
            trial.time, "time", return_value=trial.MAX_EXPIRY - 60
        ), patch.dict(
            os.environ,
            {
                "YUNZAI_PANEL_PILOT_ACCOUNT": "90001",
                "YUNZAI_HELP_PILOT_GROUP": "81001",
                "YUNZAI_PANEL_PILOT_COMMANDS": '["#刻晴面板"]',
            },
        ):
            for text in trial.FRAMES:
                self.assertEqual(await receive(text), "continue")
            self.plugin.config.phrase_pilot_user = "90002"
            for changes in (
                {"group": "81002"},
                {"group": ""},
                {"user": "90003"},
                {"account": "90003"},
                {
                    "parts": [
                        {"type": "text", "data": trial.START},
                        {"type": "at", "data": {"qq": "90001"}},
                    ]
                },
            ):
                self.assertEqual(await receive(trial.START, **changes), "continue")
            self.assertEqual(await receive(trial.START + " "), "continue")
            self.assertEqual(await receive(trial.CONTENT), "abort")
            self.assertEqual(await receive(trial.FINISH), "abort")
            self.assertFalse(stored())

            other = Target.read(self.event("合成旧草稿", group="81002"))
            tools = self.plugin.chat_tools
            tools.start_phrase(self.plugin, other, "81002", "合成旧草稿")
            previous = tools.drafts[other.conversation]
            self.assertEqual(await receive(trial.START), "abort")
            self.assertIs(tools.drafts[other.conversation], previous)
            self.assertFalse(previous.parts)
            tools.finish_phrase(other.conversation)
            await self.drain()
            self.assertIn(trial.FINISH, str(self.ctx.send.text.await_args_list))
            self.assertEqual(await receive(trial.FINISH), "abort")
            self.assertFalse(stored())

            self.assertEqual(await receive(trial.START), "abort")
            self.assertEqual(await receive("#结束添加"), "continue")
            self.assertEqual(await receive("#添加旧端合成词条"), "continue")
            self.assertEqual(await receive("#取消"), "continue")
            self.assertEqual(await receive(trial.CONTENT, user="90003"), "continue")
            self.assertEqual(await receive(trial.CONTENT), "abort")
            self.assertEqual(await receive(trial.DELETE), "abort")
            self.assertFalse(stored())

            self.assertEqual(await receive(trial.START), "abort")
            self.assertEqual(await receive(trial.CONTENT), "abort")
            self.assertEqual(await receive(trial.CONTENT), "abort")
            self.assertEqual(await receive(trial.FINISH), "abort")
            rows = stored()
            self.assertEqual(len(rows), 1)
            self.assertEqual(tuple(rows[0][:2]), ("81001", trial.WORD))
            self.assertIn(trial.CONTENT, rows[0][2])
            self.ctx.api.call.reset_mock()
            self.assertEqual(await receive(trial.WORD), "abort")
            await self.drain()
            self.assertIn(trial.CONTENT, str(self.ctx.api.call.await_args_list))
            self.assertEqual(await receive(trial.DELETE), "abort")
            self.assertEqual(await receive(trial.WORD), "abort")
            self.assertEqual(await receive(trial.START), "abort")
            self.assertFalse(stored())
            self.assertFalse(self.plugin.chat_tools.drafts)
            with self.plugin.game.store.connection() as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM phrase_groups").fetchone()[0], 0
                )
            gate.unlink()
            self.assertEqual(await receive(trial.START), "continue")

    async def test_trial_delete_rechecks_row_scope_and_uniqueness_in_transaction(self):
        from maibot_yunzai_services.transport import Target

        word = "合成事务词93"
        variants = [
            [(71, "90001", "81001", word), (72, "90001", "81001", word)],
            [(71, "90001", "81001", word), (72, "90001", "global", word)],
            [(72, "90001", "81001", word)],
            [(71, "90001", "81001", word.removesuffix("93"))],
            [(71, "90001", "81002", word)],
            [(71, "90003", "81001", word)],
        ]
        self.plugin.config.owners = ["90002"]
        event = self.event(f"#删除{word}")
        target = Target.read(event)

        async def delete():
            reply = await self.plugin.chat_tools.handle(
                self.plugin,
                target,
                f"#删除{word}",
                [],
                "",
                exact_phrase=True,
                expected_phrase_id=71,
                expected_phrase_parts="[]",
            )
            self.assertTrue(reply)
            await self.drain()

        def put(rows):
            with self.plugin.game.store.connection(True) as db:
                db.execute("DELETE FROM phrases")
                db.executemany(
                    "INSERT INTO phrases(id, account, grp, word, parts) VALUES(?,?,?,?,'[]')",
                    rows,
                )

        def actual():
            with self.plugin.game.store.connection() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT id, account, grp, word FROM phrases ORDER BY id"
                    )
                ]

        for rows in variants:
            with self.subTest(rows=rows):
                put(rows)
                await delete()
                self.assertEqual(actual(), rows)
        put([(71, "90001", "81001", word)])
        with self.plugin.game.store.connection(True) as db:
            db.execute("UPDATE phrases SET parts=? WHERE id=71", ('["替换"]',))
        await delete()
        self.assertEqual(actual(), [(71, "90001", "81001", word)])
        put([(71, "90001", "81001", word), (72, "90001", "81001", "旁边的合成词")])
        await delete()
        self.assertEqual(actual(), [(72, "90001", "81001", "旁边的合成词")])


OLD_PHRASES = r"""
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import {createRequire} from 'node:module'
const data=JSON.parse(fs.readFileSync(0,'utf8'))
const lodash=createRequire(path.resolve('engine/package.json'))('lodash')
const scope={
    plugin:class{},
    cfg:{bot:{'/→#':true},getGroup:()=>({botAlias:['麦麦']})},
    lodash, Bot:{makeForwardArray:async value=>value},
    logger:{mark(){}},
}
vm.runInNewContext(data.code.replace(/^import .+$/gm,'')
    .replace('export const messageMap =','globalThis.messageMap =')
    .replace('export class add','globalThis.Add = class add'),scope)
const app=new scope.Add(), replies=[]
app.getGroupId=()=>{app.group_id='81001'}
app.initGlobalMessageMap=async()=>{}
app.initMessageMap=async()=>{}
app.reply=value=>{replies.push(value);return value}
app.saveJson=async()=>{}
app.delFile=async()=>{}
app.e={self_id:'90001',user_id:'90002',isMaster:true,isGroup:true,group_id:'81001'}
const text=x=>[{type:'text',data:{text:x}}]
scope.messageMap['81001']=new Map([
    ['线',[text('short')]],['线1',[text('first'),text('second')]],
    ['线4',[text('literal')]],
])
scope.messageMap.global=new Map([['线1',[text('third')]]])
app.e.raw_message='麦麦线12'
await app.getMessage()
app.e.msg='#删除线12'
app.e.raw_message=app.e.msg
await app.del()
app.e.msg='#词条列表'
await app.list()
let context={keyWord:'媒体',addGroupId:'81001',message:[]}
app.getContext=()=>context
app.finish=()=>{}
app.e.msg='继续'
app.e.message=[
  {type:'text',data:{text:'开头'}},{type:'image',file:'original.jpg'},{type:'face',id:7},
  {type:'text',data:{text:'结尾'}},
]
await app.addContext()
app.e.msg='完成，#结束添加'
await app.addContext()
process.stdout.write(JSON.stringify({replies,media:scope.messageMap['81001'].get('媒体')[0]}),()=>process.exit(0))
"""


@unittest.skipUnless(os.environ.get("TRSS_REFERENCE"), "TRSS_REFERENCE is unset")
class FixedTrssPhraseOracleTests(unittest.TestCase):
    def test_deployed_legacy_lookup_delete_list_and_media(self):
        ref = Path(os.environ["TRSS_REFERENCE"]) / "plugins" / "system" / "add.js"
        fixture = subprocess.run(
            ["node", "--input-type=module", "-e", OLD_PHRASES],
            input=json.dumps({"code": ref.read_text(encoding="utf-8")}),
            encoding="utf-8",
            capture_output=True,
            timeout=10,
            cwd=Path(create_plugin.__code__.co_filename).resolve().parent,
        )
        self.assertEqual(fixture.returncode, 0, fixture.stderr)
        replay = json.loads(fixture.stdout)
        self.assertEqual(
            replay["replies"],
            [
                [{"type": "text", "data": {"text": "second"}}],
                "删除成功：线1(2)",
                ["消息列表：第1页，共3条", "3. 线4(1)\n2. 线1(1)\n1. 线(1)"],
                "添加成功：媒体",
            ],
        )
        self.assertEqual(
            [part["type"] for part in replay["media"]],
            ["text", "image", "face", "text"],
        )
