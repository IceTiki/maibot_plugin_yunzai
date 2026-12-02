"""Check Yunzai wall-clock schedules at the host scheduler boundary."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from datetime import datetime, timedelta, timezone

from yunzai.subscriptions import DEFAULT_PUSH_TIME, due_schedules, next_push


class PushScheduleTests(unittest.TestCase):
    def test_scopes_keep_wall_clock_and_coalesce_missed_ticks(self):
        now = datetime(2026, 11, 26, 10, 4, 55, tzinfo=timezone(timedelta(hours=8)))
        special = "5 5 10 * * ?"
        schedules = {DEFAULT_PUSH_TIME, special}
        deadlines = {}
        self.assertEqual(due_schedules(now, schedules, deadlines), (set(), 5))
        self.assertEqual(
            due_schedules(now + timedelta(seconds=5), schedules, deadlines),
            ({DEFAULT_PUSH_TIME}, 5),
        )
        self.assertEqual(
            due_schedules(now + timedelta(seconds=10), schedules, deadlines)[0],
            {special},
        )
        after_sleep = now + timedelta(minutes=40)
        self.assertEqual(
            due_schedules(after_sleep, schedules, deadlines)[0], {DEFAULT_PUSH_TIME}
        )
        self.assertEqual(due_schedules(after_sleep, schedules, deadlines)[0], set())
        due_schedules(after_sleep, {DEFAULT_PUSH_TIME}, deadlines)
        self.assertNotIn(special, deadlines)

    def test_five_fields_and_invalid_input(self):
        now = datetime(2026, 11, 26, 10, 4, 55, tzinfo=timezone.utc)
        self.assertEqual(
            next_push("*/5 * * * *", now), (now + timedelta(seconds=5)).timestamp()
        )
        with self.assertRaises(ValueError):
            next_push("any time", now)

    def test_bad_account_schedule_does_not_block_valid_schedules(self):
        now = datetime(2026, 11, 26, 10, 4, 55, tzinfo=timezone.utc)
        broken = "0 0 impossible * * ?"
        expressions = {DEFAULT_PUSH_TIME, broken}
        deadlines = {}
        self.assertEqual(due_schedules(now, expressions, deadlines), (set(), 5))
        self.assertEqual(
            due_schedules(now + timedelta(seconds=5), expressions, deadlines)[0],
            {DEFAULT_PUSH_TIME},
        )
        self.assertNotIn(broken, deadlines)


class SubscriptionTickTests(unittest.IsolatedAsyncioTestCase):
    async def test_loaded_scheduler_sends_due_activity_and_stops_on_unload(self):
        from maibot_sdk.context import PluginContext, PluginPaths
        from maibot_yunzai_services import community, news
        from maibot_yunzai_services.subscriptions import subscribe
        from maibot_yunzai_services.transport import Target
        from plugin import create_plugin

        target = Target("qq", "90001", "90002", "90003", "", "")
        parts = [{"type": "text", "data": {"text": "合成到期活动"}}]
        now = datetime(2026, 11, 26, 11, 4, 55, tzinfo=community.CN)

        for pilot in (False, True):
            with self.subTest(strict_pilot=pilot), tempfile.TemporaryDirectory() as tmp:
                sleeps = asyncio.Queue()
                resume = asyncio.Event()
                cancelled = asyncio.Event()

                async def controlled_sleep(delay):
                    sleeps.put_nowait(delay)
                    try:
                        await resume.wait()
                        resume.clear()
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise

                plugin = create_plugin()
                plugin.set_plugin_config({"plugin": {"enabled": True, "config_version": "0.1.0"}})
                plugin.config.groups = [target.group]
                plugin.config.panel_pilot_require_raw_text = pilot
                path = Path(tmp)
                ctx = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
                ctx.api.call = AsyncMock(return_value={"retcode": 0, "data": {"message_id": 17}})
                plugin._set_context(ctx)
                scheduler_asyncio = SimpleNamespace(
                    create_task=asyncio.create_task,
                    gather=asyncio.gather,
                    Semaphore=asyncio.Semaphore,
                    sleep=controlled_sleep,
                )
                real_tick = community.Community.scheduled_tick
                with (
                    patch.dict(os.environ) as environment,
                    patch("plugin.asyncio", scheduler_asyncio),
                    patch.object(community, "datetime", wraps=datetime) as clock,
                    patch.object(
                        community.Community, "scheduled_tick", autospec=True, side_effect=real_tick
                    ) as scheduled,
                    patch.object(news, "activity_warning", return_value={"42": parts}) as warnings,
                    patch.object(news, "api", side_effect=AssertionError("Unexpected network access")),
                ):
                    for key in ("YUNZAI_HELP_PILOT_GROUP", "YUNZAI_PANEL_PILOT_COMMAND", "YUNZAI_PANEL_PILOT_COMMANDS"):
                        environment.pop(key, None)
                    if pilot:
                        environment["YUNZAI_HELP_PILOT_GROUP"] = target.group
                    clock.now.return_value = now
                    await plugin.on_load()
                    try:
                        store = plugin.game.store
                        subscribe(store, target, "gs", "到期活动")
                        self.assertEqual(await asyncio.wait_for(sleeps.get(), 2), 300 if pilot else 5)
                        ctx.api.call.assert_not_awaited()
                        clock.now.return_value = now + timedelta(seconds=5)
                        resume.set()
                        await asyncio.wait_for(sleeps.get(), 2)
                        with store.connection() as db:
                            cursor = db.execute("SELECT last FROM subscriptions").fetchone()[0]
                        if pilot:
                            scheduled.assert_not_awaited()
                            warnings.assert_not_called()
                            ctx.api.call.assert_not_awaited()
                            self.assertEqual(cursor, "")
                        else:
                            self.assertEqual(scheduled.await_count, 2)
                            warnings.assert_called_once()
                            ctx.api.call.assert_awaited_once_with(
                                "maibot-team.snowluma-adapter.adapter.napcat.group.send_group_msg",
                                params={"group_id": target.group, "message": parts},
                            )
                            self.assertEqual(cursor, now.date().isoformat())
                    finally:
                        await plugin.on_unload()
                    self.assertTrue(cancelled.is_set())
                    self.assertTrue(plugin.scheduler.cancelled())

    async def test_account_schedule_filters_only_automatic_delivery(self):
        from yunzai.community import Community
        from yunzai.store import Store
        from yunzai.subscriptions import ensure_subscriptions, subscribe
        from yunzai.transport import Target

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "data.sqlite")
            ensure_subscriptions(store)
            community = Community(SimpleNamespace(store=store))
            for account in ("a", "b"):
                subscribe(store, Target("qq",account,"123","321","",""),"gs","资讯")
            with store.connection(True) as db:
                db.execute("INSERT INTO news_settings VALUES(?,?)", ("a",json.dumps({"pushTime":"0 0 10 * * ?"})))
            plugin = SimpleNamespace(allowed=lambda t:True, enabled_for=lambda *_:True,deliver=AsyncMock())
            with patch("yunzai.community.fetch_news",return_value=[]) as fetch:
                await community.tick(plugin, schedule=({"a":"0 0 10 * * ?"}, {"0 0 10 * * ?"}), only=("b","gs","资讯"))
                fetch.assert_not_called()
                await community.tick(plugin, only=("b","gs","资讯"))
                fetch.assert_called_once_with("gs","资讯")
