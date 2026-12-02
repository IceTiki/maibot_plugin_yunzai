"""Exercise ordinary QQ news delivery and retry through the plugin entry points."""

import asyncio
import base64
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import create_plugin
from maibot_yunzai_services import community, news
from maibot_yunzai_services.subscriptions import DEFAULT_PUSH_TIME, subscribe, subscription_key
from maibot_yunzai_services.transport import Target


ARTICLE_ID = "123456"
SUBJECT = "合成公告"
COVER = "https://upload-bbs.mihoyo.com/synthetic-cover.jpg"
POST = {
    "post_id": ARTICLE_ID,
    "subject": SUBJECT,
    "created_at": 123456789,
    "content": "<p>合成内容</p>",
    "images": [COVER],
}


def public_api(endpoint, **params):
    if endpoint == news.LIST:
        return {"list": [{"post": POST}]}
    if endpoint.endswith("/getPostFull"):
        return {"post": {"post": POST}}
    if endpoint.endswith("/user_instant/search/list"):
        return {"list": [{"post": {"post": POST}}]}
    raise AssertionError("Unexpected public endpoint")


def contents(title, *images):
    return [
        {"type": "text", "data": {"text": title}},
        *(
            {
                "type": "image",
                "data": {"file": "base64://" + base64.b64encode(page).decode()},
            }
            for page in images
        ),
    ]


class NewsDeliveryTests(unittest.IsolatedAsyncioTestCase):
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
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        endpoints = patch.object(news, "api", side_effect=public_api)
        pictures = patch.object(news, "pictures", new=AsyncMock(return_value={}))
        self.api = endpoints.start()
        pictures.start()
        self.addCleanup(endpoints.stop)
        self.addCleanup(pictures.stop)

    @staticmethod
    def event(text, group="81001"):
        return {
            "platform": "qq",
            "user_id": "90002",
            "group_id": group,
            "stream_id": "synthetic",
            "message": {
                "account_id": "90001",
                "raw_message": {"type": "text", "data": text},
            },
        }

    async def drain(self):
        await asyncio.wait_for(asyncio.gather(*self.plugin.inbox_tasks.values()), 2)

    async def native(self, text, group="81001"):
        result = await self.plugin.community_command(
            text=text, **self.event(text, group)
        )
        self.assertTrue(result[0])
        await self.drain()

    def expect_single(self, title, page, group="81001"):
        self.ctx.api.call.assert_awaited_once()
        call = self.ctx.api.call.await_args
        self.assertTrue(
            call.args[0].endswith("send_group_msg" if group else "send_private_msg")
        )
        params = call.kwargs["params"]
        self.assertEqual(params["group_id" if group else "user_id"], group or "90002")
        self.assertEqual(params["message"], contents(title, page))

    def expect_forward(self, title, *pages):
        self.ctx.api.call.assert_awaited_once()
        call = self.ctx.api.call.await_args
        self.assertTrue(call.args[0].endswith("send_group_forward_msg"))
        params = call.kwargs["params"]
        self.assertEqual(params["group_id"], "81001")
        self.assertEqual(params["summary"], title)
        nodes = params["messages"]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["type"], "node")
        self.assertEqual(nodes[0]["data"]["content"], contents(title, *pages))

    async def test_private_listing_sends_title_and_single_image_together(self):
        with patch("plugin.render_news_pages", return_value=[b"listing page"]):
            await self.native("资讯列表", group="")
        self.expect_single("原神资讯：米游社原神资讯列表", b"listing page", group="")

    async def test_long_article_uses_one_ordered_forward_node(self):
        with patch(
            "plugin.render_news_pages", return_value=[b"first", b"second", b"third"]
        ):
            await self.native("#星铁公告1")
        self.expect_forward(
            "崩坏星穹铁道公告：" + SUBJECT, b"first", b"second", b"third"
        )

    async def test_estimate_cover_only_appends_to_a_long_article(self):
        with patch.object(
            news, "estimate_cover", new=AsyncMock(return_value=b"cover")
        ) as cover:
            with patch("plugin.render_news_pages", return_value=[b"long1", b"long2"]):
                await self.native("#原石预估")
            self.expect_forward(SUBJECT, b"long1", b"long2", b"cover")
            self.assertEqual(cover.await_args.args[1], COVER)
            self.ctx.api.call.reset_mock()
            cover.reset_mock()
            with patch("plugin.render_news_pages", return_value=[b"short"]):
                await self.native("#原石预估")
            self.expect_single(SUBJECT, b"short")
            cover.assert_not_awaited()

    async def test_missing_cached_cover_still_delivers_all_estimate_pages(self):
        missing = str(self.plugin.game.store.path.parent / "removed-cover.jpg")

        async def cached_images(folder, urls):
            return {url: missing for url in urls}

        with (
            patch.object(news, "pictures", side_effect=cached_images),
            patch("plugin.render_news_pages", return_value=[b"first", b"second"]),
        ):
            await self.native("#原石预估")
        self.expect_forward(SUBJECT, b"first", b"second")

    async def test_hook_ignores_disabled_and_ordinary_chat_then_aborts_before_io(self):
        with patch.object(
            self.plugin, "group_options", return_value={"disable": ["米游社资讯"]}
        ):
            self.assertEqual(
                await self.plugin.followup(**self.event("资讯列表")),
                {"action": "continue"},
            )
        self.assertEqual(
            await self.plugin.followup(**self.event("今晚一起聊聊公告和资讯")),
            {"action": "continue"},
        )
        for override in ({"account_id": "90002"}, {"is_notify": True}):
            event = self.event("资讯列表")
            event["message"].update(override)
            handled, _, _ = await self.plugin.community_command(
                text="资讯列表", **event
            )
            self.assertFalse(handled)
        self.api.assert_not_called()
        self.ctx.api.call.assert_not_awaited()
        started = asyncio.Event()
        release = asyncio.Event()
        original = news.render

        async def delayed_query(*args, **kwargs):
            started.set()
            await release.wait()
            return await original(*args, **kwargs)

        with (
            patch.object(news, "render", side_effect=delayed_query),
            patch("plugin.render_news_pages", return_value=[b"article"]),
        ):
            result = await asyncio.wait_for(
                self.plugin.followup(**self.event("公告1")), 1
            )
            self.assertEqual(result, {"action": "abort"})
            await asyncio.wait_for(started.wait(), 1)
            self.api.assert_not_called()
            self.ctx.api.call.assert_not_awaited()
            release.set()
            await self.drain()
        self.expect_single("原神公告：" + SUBJECT, b"article")

    async def test_push_retries_render_failure_without_advancing_cursor(self):
        target = Target.read(self.event(""))
        store = self.plugin.game.store
        subscribe(store, target, "gs", "资讯")
        scope = target.account, "gs", "资讯"

        def cursor():
            with store.connection() as db:
                return db.execute("SELECT last FROM subscriptions").fetchone()[0]

        before = cursor()
        with (
            patch.object(
                community,
                "fetch_news",
                return_value=[(ARTICLE_ID, SUBJECT, int(time.time()))],
            ),
            patch(
                "plugin.render_news_pages",
                side_effect=[ValueError("fixture"), [b"retried page"]],
            ) as renderer,
        ):
            self.assertEqual(await self.plugin.community.tick(self.plugin, scope), 0)
            self.assertEqual(cursor(), before)
            self.ctx.api.call.assert_not_awaited()
            self.assertEqual(await self.plugin.community.tick(self.plugin, scope), 1)
            self.expect_single("原神资讯推送：" + SUBJECT, b"retried page")
            self.assertEqual(cursor(), ARTICLE_ID)
            self.assertEqual(await self.plugin.community.tick(self.plugin, scope), 0)
            self.assertEqual(renderer.call_count, 2)

    async def test_push_retries_only_the_group_rejected_by_snowluma(self):
        store = self.plugin.game.store
        activity = [{"type": "text", "data": {"text": "合成到期活动"}}]
        now = datetime.now(community.CN).replace(hour=11)
        stamp = int(time.time())

        for kind, group_ids, cursor, lease_kind in (
            ("资讯", ("81101", "81102"), ARTICLE_ID, "米游社新闻"),
            ("到期活动", ("81201", "81202"), now.date().isoformat(), "到期活动"),
        ):
            with self.subTest(kind=kind):
                bad_group, good_group = group_ids
                targets = {group: Target.read(self.event("", group)) for group in group_ids}
                streams = {group: subscription_key(target) for group, target in targets.items()}
                for target in targets.values():
                    subscribe(store, target, "gs", kind)
                self.ctx.api.call.reset_mock()
                attempts = {group: 0 for group in group_ids}

                async def onebot(action, *, params):
                    group = params["group_id"]
                    self.assertTrue(action.endswith("group.send_group_msg"))
                    self.assertEqual(
                        params["message"],
                        contents("原神资讯推送：" + SUBJECT, b"article") if kind == "资讯" else activity,
                    )
                    with store.connection() as db:
                        lease = db.execute(
                            "SELECT kind,expires FROM push_leases WHERE stream=?",
                            (streams[group],),
                        ).fetchall()
                    self.assertEqual(len(lease), 1)
                    self.assertEqual(lease[0][0], lease_kind)
                    self.assertGreater(lease[0][1], int(time.time()))
                    attempts[group] += 1
                    if group == bad_group and attempts[group] == 1:
                        return {"status": "failed", "retcode": 1200}
                    return {"status": "ok", "retcode": 0, "data": {"message_id": 51}}

                def check_state(succeeded):
                    with store.connection() as db:
                        self.assertEqual(db.execute("SELECT * FROM push_leases").fetchall(), [])
                        for group, stream in streams.items():
                            self.assertEqual(
                                db.execute(
                                    "SELECT last FROM subscriptions WHERE stream=? AND kind=?",
                                    (stream, kind),
                                ).fetchone(),
                                (cursor if group in succeeded else "",),
                            )
                            receipts = db.execute(
                                "SELECT game,post,expires FROM news_deliveries WHERE stream=?",
                                (stream,),
                            ).fetchall()
                            if kind == "资讯" and group in succeeded:
                                self.assertEqual(len(receipts), 1)
                                self.assertEqual(receipts[0][:2], ("gs", ARTICLE_ID))
                                self.assertGreater(receipts[0][2], stamp)
                            else:
                                self.assertEqual(receipts, [])

                self.ctx.api.call.side_effect = onebot
                scope = targets[bad_group].account, "gs", kind
                due = ({}, {DEFAULT_PUSH_TIME})
                with (
                    patch.object(community, "fetch_news", return_value=[(ARTICLE_ID, SUBJECT, stamp)]),
                    patch.object(community, "datetime", wraps=datetime) as clock,
                    patch.object(news, "activity_warning", return_value={"42": activity}),
                    patch("plugin.render_news_pages", return_value=[b"article"]),
                ):
                    clock.now.return_value = now
                    self.assertEqual(await self.plugin.community.tick(self.plugin, scope, schedule=due), 1)
                    self.assertEqual(attempts, {bad_group: 1, good_group: 1})
                    check_state({good_group})
                    self.assertEqual(await self.plugin.community.tick(self.plugin, scope, schedule=due), 1)
                    self.assertEqual(attempts, {bad_group: 2, good_group: 1})
                    check_state(set(group_ids))
                    self.assertEqual(await self.plugin.community.tick(self.plugin, scope, schedule=due), 0)
                    self.assertEqual(self.ctx.api.call.await_count, 3)
                    check_state(set(group_ids))

    async def test_subscription_permissions_and_native_confirmation(self):
        denied = self.event("##星铁开启资讯推送")
        with patch.object(self.ctx.send, "text", new=AsyncMock()) as reply:
            self.ctx.api.call.return_value = {"role": "member"}
            await self.plugin.community_command(text="##星铁开启资讯推送", **denied)
            self.assertEqual(reply.await_args.args[0], "暂无权限，只有管理员才能操作")
            self.ctx.api.call.return_value = {"role": "admin"}
            await self.plugin.community_command(text="##星铁开启资讯推送", **denied)
            self.assertEqual(
                reply.await_args.args[0],
                "崩坏星穹铁道资讯推送已开启\n如有最新资讯将自动推送至此",
            )
            await self.plugin.community_command(text="星铁关闭资讯推送", **denied)
            self.assertEqual(reply.await_args.args[0], "崩坏星穹铁道资讯推送已关闭")
            await self.plugin.community_command(
                text="开启公告推送", **self.event("开启公告推送", group="")
            )
            self.assertEqual(reply.await_args.args[0], "推送请在群聊中设置")
        with self.plugin.game.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM subscriptions").fetchone()[0], 0
            )

    async def test_manual_push_combines_categories_for_only_the_current_robot(self):
        target = Target.read(self.event(""))
        alt_group = Target.read(self.event("", group="81002"))
        alt_bot = Target.read(
            {**self.event("", group="81003"), "message": {"account_id": "90003"}}
        )
        store = self.plugin.game.store
        subscribe(store, target, "gs", "公告")
        subscribe(store, target, "gs", "资讯")
        subscribe(store, alt_group, "sr", "资讯")
        subscribe(store, alt_bot, "gs", "资讯")
        with store.connection(True) as db:
            db.execute(
                "INSERT INTO news_settings VALUES(?,?)",
                (target.account, '{"maxNum":1}'),
            )
        stamp = int(time.time())

        def incoming(game, kind):
            return {
                ("gs", "公告"): [("30", "newer", stamp)],
                ("gs", "资讯"): [("20", "older", stamp)],
                ("sr", "资讯"): [("21", "other game", stamp)],
            }[(game, kind)]

        def fetched_ids():
            return [
                call.kwargs["post_id"]
                for call in self.api.call_args_list
                if call.args[0].endswith("/getPostFull")
            ]

        with (
            patch.object(community, "fetch_news", side_effect=incoming) as fetch,
            patch("plugin.render_news_pages", return_value=[b"fixture image"]),
            patch.object(self.ctx.send, "text", new=AsyncMock()) as text,
        ):
            self.assertEqual(
                await self.plugin.followup(**self.event("#星铁推送公告")),
                {"action": "abort"},
            )
            await self.drain()
            self.assertEqual(text.await_args.args[0], "只有主人可以使用此命令")
            fetch.assert_not_called()
            text.reset_mock()
            self.plugin.config.owners = ["90002"]
            self.assertEqual(
                await self.plugin.followup(**self.event("#星铁推送公告")),
                {"action": "abort"},
            )
            await self.drain()
            self.assertEqual(fetched_ids(), ["20", "21"])
            self.assertEqual(
                [
                    call.kwargs["params"]["group_id"]
                    for call in self.ctx.api.call.await_args_list
                ],
                ["81001", "81002"],
            )
            text.assert_not_awaited()
            await self.native("#推送资讯")
            self.assertEqual(fetched_ids(), ["20", "21", "30"])
            text.assert_not_awaited()

    async def test_cross_kind_post_receipt_survives_a_second_tick(self):
        target = Target.read(self.event(""))
        store = self.plugin.game.store
        subscribe(store, target, "gs", "公告")
        subscribe(store, target, "gs", "资讯")
        stamp = int(time.time())
        with (
            patch.object(
                community, "fetch_news", return_value=[(ARTICLE_ID, SUBJECT, stamp)]
            ),
            patch(
                "plugin.render_news_pages", return_value=[b"first time only"]
            ) as renderer,
        ):
            self.assertEqual(
                await self.plugin.community.tick(
                    self.plugin, (target.account, "gs", "公告")
                ),
                1,
            )
            self.assertEqual(
                await self.plugin.community.tick(
                    self.plugin, (target.account, "gs", "资讯")
                ),
                0,
            )
            self.expect_single("原神公告推送：" + SUBJECT, b"first time only")
            renderer.assert_called_once()
        with store.connection() as db:
            self.assertEqual(
                db.execute("SELECT last FROM subscriptions ORDER BY kind").fetchall(),
                [(ARTICLE_ID,), (ARTICLE_ID,)],
            )
            receipts = db.execute("SELECT post,expires FROM news_deliveries").fetchall()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0][0], ARTICLE_ID)
        self.assertGreater(receipts[0][1], stamp + 9 * 3600)
