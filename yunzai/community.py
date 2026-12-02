"""Group-scoped rankings, subscriptions, custom aliases and public game news."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import aliases, news, strategy
from .game import Card, Game, GAMES
from .transport import Target
from .media import MiaoView, ROOT
from .calendar import CALENDAR_PATTERN, calendar
from .rankings import RANK, Rankings
from .subscriptions import (
    DEFAULT_PUSH_TIME,
    due_schedules,
    ensure_subscriptions,
    subscribe,
    unsubscribe,
)

COMMUNITY_PATTERN = r"^[#*/%](?:原神|星铁|绝区零)?(?:(?:公告|资讯|活动)(?:列表|\d{1,2})?|(?:开启|关闭)(?:公告|资讯)推送|(?:开启|关闭)体力推送|(?:养成|培养)计算.*|.{0,24}卡池(?:详情|详细|帮助)?|日历(?:列表)?|.{1,24}?(?:伤害|评分|双暴|双爆)?(?:排行|排名))$"
COMMUNITY_PATTERN = "(?:" + COMMUNITY_PATTERN + ")|(?:^[#*](?:原神|星铁)?" + RANK + "$)"
COMMUNITY_PATTERN += rf"|^[#*](?:星铁)?{aliases.MIAO_PATTERN}$"
COMMUNITY_PATTERN += r"|(?:^[#*](?:原神|星铁)?" + aliases.PATTERN + "$)"
COMMUNITY_PATTERN += r"|^(?:" + news.PATTERN + ")$"
COMMUNITY_PATTERN += r"|^#?" + strategy.PATTERN + "$"
PUSH = rf"(?:(?P<game>{news.PREFIX}))?(?P<action>开启|关闭)(?P<kind>公告推送|资讯推送|体力推送|到期活动(?:预警)?(?:推送)?)"
COMMUNITY_PATTERN += rf"|^(?:(?:#*|\*)(?:{news.PREFIX})?(?:开启|关闭)(?:(?:公告|资讯|体力)推送|到期活动(?:预警)?(?:推送)?))$"
CN = timezone(timedelta(hours=8))


MANUAL_PUSH = rf"(?:(?P<game>{news.PREFIX}))?推送(?P<kind>公告|资讯)"
COMMUNITY_PATTERN += r"|^#" + MANUAL_PUSH + "$"
COMMUNITY_PATTERN += "|" + CALENDAR_PATTERN
NEWS_DEFAULTS = json.loads((ROOT / "engine/news-settings.json").read_text("utf8"))


def fetch_news(game: str, kind: str) -> list[tuple[str, str, int]]:
    query = urlencode(
        {
            "gids": {"gs": 2, "sr": 6, "zzz": 8, "bbb": 1, "bb": 3, "wd": 4}[game],
            "page_size": 20,
            "type": {"公告": 1, "资讯": 3, "活动": 2}[kind],
        }
    )
    request = Request(
        "https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList?" + query,
        headers={"User-Agent": "MaiBot-Yunzai/0.1"},
    )
    with urlopen(request, timeout=10) as r:
        data = json.loads(r.read(2 * 1024 * 1024))
    if data.get("retcode") != 0:
        raise ValueError("米游社资讯服务暂不可用")
    return [
        (
            str(item["post"]["post_id"]),
            item["post"]["subject"],
            int(item["post"]["created_at"]),
        )
        for item in data["data"]["list"]
    ]


class Community:
    def __init__(self, game: Game):
        self.game = game
        self.store = game.store
        self.rankings = Rankings(self.store)
        ensure_subscriptions(self.store)

    async def command(
        self,
        target: Target,
        game: str,
        cmd: str,
        admin: bool,
        stream: str,
        moderator: bool = False,
        rank_number: int = 15,
        alias_permission: int = 0,
        *,
        group_rank: bool = True,
        group_members: set[str] | None = None,
        growth_notice: Callable[[str], Awaitable[None]] | None = None,
    ):
        if re.fullmatch(strategy.PATTERN, cmd):
            return await strategy.command(self.store, target, cmd)
        if re.fullmatch(aliases.MIAO_PATTERN, cmd):
            return aliases.miao_command(self.store, target, cmd)
        if re.fullmatch(aliases.PATTERN, cmd):
            return aliases.command(
                target,
                self.store,
                game,
                cmd,
                admin,
                moderator,
                alias_permission,
                self.game.expect,
            )
        if cmd.startswith(("养成计算", "培养计算")):
            if game != "gs":
                return None
            uid_match = re.search(r"(?<![0-9])(?:18|[1-9])[0-9]{8}(?![0-9])", cmd)
            if uid_match:
                uid = uid_match[0]
                cmd = cmd[: uid_match.start()] + cmd[uid_match.end() :]
            else:
                uids = self.store.bindings(target.owner, "gs")
                uid = uids[0] if uids else ""
            data = await self.game.calc(
                "grow",
                text="#" + cmd,
                aliases=self.store.character_aliases(target.account),
                uid=uid,
                avatars=self.store.avatars("gs", uid) if uid else {},
            )
            if not isinstance(data, dict):
                return data
            from .calculator import profile_growth_view

            if growth_notice:
                await growth_notice(f"正在计算{data['title']}的养成材料，请稍候...")
            return await profile_growth_view(self.game, target, uid, data)
        if re.fullmatch(RANK, cmd):
            return await self.rankings.query(
                self.game,
                target,
                game,
                cmd,
                admin,
                moderator,
                rank_number,
                enabled_globally=group_rank,
                group_members=group_members,
            )
        push = re.fullmatch(PUSH, cmd)
        if push:
            game = news.GAMES.get(push["game"], game)
            kind = (
                "到期活动" if push["kind"].startswith("到期活动") else push["kind"][:-2]
            )
            if kind == "到期活动" and game not in {"gs", "sr"}:
                return None
            if kind != "体力" and not target.group:
                return "推送请在群聊中设置"
            if target.group and kind == "体力":
                return "体力提醒请在私聊订阅；群资讯推送由群管理员或主人管理"
            if target.group and not (admin or moderator):
                return "暂无权限，只有管理员才能操作"
            if push["action"] == "开启" and kind == "体力":
                self.game.required_uid(target, game)
            if push["action"] == "关闭":
                unsubscribe(self.store, target, game, kind)
            else:
                subscribe(self.store, target, game, kind)
            if kind == "体力":
                return cmd + "成功"
            action = push["action"]
            if kind == "到期活动":
                text = f"{GAMES[game]}活动到期预警推送已{action}"
                reminder = "如有即将到期的活动将自动推送至此"
            else:
                text = f"{news.VIEW_NAMES[game]}{kind}推送已{action}"
                reminder = f"如有最新{kind}将自动推送至此"
            return text + ("\n" + reminder if action == "开启" else "")
        if re.fullmatch(news.PATTERN, cmd) or re.fullmatch(news.PATTERN, "#" + cmd):
            return await news.render(self.game, game, cmd)
        if cmd in {"日历", "日历列表"}:
            return await calendar(self.game, game, cmd.endswith("列表"))
        if game == "zzz":
            return "当前卡池档案覆盖原神与星铁"
        if cmd.startswith("卡池") or cmd.endswith("帮助"):
            return "【卡池查询命令帮助】\n\n📖 历史卡池查询\n✅ #x.x卡池  查原神历史卡池\n    #6.0卡池\n    #6.7上半卡池\n\n✅ *x.x卡池  查星铁历史卡池\n    *3.0卡池\n    *4.1下半卡池\n\n🔍 原神/星铁角色/武器穿透查询\nℹ️ #角色/武器名卡池\n    #白厄卡池\n    #舞舞舞卡池\n\nℹ️ #角色/武器名卡池详情|详细\n    #火神卡池详情"
        data = await self.game.calc("findPool", game=game, command=cmd)
        if not data or not data.get("pools"):
            return "未找到对应的卡池信息"
        return MiaoView("pool", data)

    async def scheduled_tick(self, plugin, deadlines: dict[str, float]) -> float:
        with self.store.connection() as db:
            rows = db.execute("SELECT account,data FROM news_settings").fetchall()
        times = {
            account: json.loads(raw).get("pushTime", DEFAULT_PUSH_TIME)
            for account, raw in rows
        }
        expressions = {
            expr for expr in times.values() if isinstance(expr, str) and expr
        }
        expressions.add(DEFAULT_PUSH_TIME)
        due, delay = due_schedules(datetime.now(CN), expressions, deadlines)
        if due:
            await self.tick(plugin, schedule=(times, due))
            delay = min(deadlines.values()) - time.time()
        return max(0, min(300, delay))

    async def _send_updates(self, plugin, target, stream, game, kind, last, updates):
        if not updates or updates[0][0] == last:
            return 0, last
        now = int(time.time())
        lease_expiry = now + 300
        is_news = kind in {"公告", "资讯"}
        lease_kind = "米游社新闻" if is_news else kind
        with self.store.connection(True) as db:
            current = db.execute(
                "SELECT last FROM subscriptions WHERE stream=? AND game=? AND kind=?",
                (stream, game, kind),
            ).fetchone()
            if current != (last,):
                return 0, last
            reserved = db.execute(
                """INSERT INTO push_leases VALUES(?,?,?,?) ON CONFLICT(stream,game,kind)
                DO UPDATE SET expires=excluded.expires WHERE push_leases.expires<=?""",
                (stream, game, lease_kind, lease_expiry, now),
            ).rowcount
        if not reserved:
            return 0, last
        sent = 0
        try:
            for new, payload in updates:
                if is_news and payload is None:
                    with self.store.connection() as db:
                        already_sent = db.execute(
                            "SELECT 1 FROM news_deliveries WHERE stream=? AND game=? AND post=? AND expires>?",
                            (stream, game, new, int(time.time())),
                        ).fetchone()
                    if already_sent:
                        payload = ""
                if payload is None:
                    payload = await news.article(self.game, game, new)
                    if isinstance(payload, MiaoView) and payload.mode == "newsArticle":
                        title = payload.values["data"]["data"]["post"]["subject"]
                        payload.values.update(
                            caption=f"{news.VIEW_NAMES[game]}{kind}推送：{title}",
                            push=True,
                        )
                if payload:
                    if kind == "到期活动":
                        await plugin.chat_tools.send_parts(plugin, target, payload)
                    else:
                        await plugin.deliver(target, payload)
                    sent += 1
                with self.store.connection(True) as db:
                    if is_news and payload:
                        db.execute(
                            "INSERT OR REPLACE INTO news_deliveries VALUES(?,?,?,?)",
                            (stream, game, new, int(time.time()) + 3600 * 10),
                        )
                    changed = db.execute(
                        """UPDATE subscriptions SET last=? WHERE stream=? AND game=? AND kind=? AND last=?""",
                        (new, stream, game, kind, last),
                    ).rowcount
                if not changed:
                    break
                last = new
        except Exception as exc:
            plugin.ctx.logger.warning(
                "订阅查询失败 %s/%s %s", game, kind, type(exc).__name__
            )
        finally:
            with self.store.connection(True) as db:
                db.execute(
                    "DELETE FROM push_leases WHERE stream=? AND game=? AND kind=? AND expires=?",
                    (stream, game, lease_kind, lease_expiry),
                )
        return sent, last

    async def _news_tick(self, plugin, groups, configurations):
        sent = 0
        feeds = {}
        if groups:
            with self.store.connection(True) as db:
                db.execute(
                    "DELETE FROM news_deliveries WHERE expires<=?", (int(time.time()),)
                )
        for (account, _, game), subscriptions in groups.items():
            config = {**NEWS_DEFAULTS, **configurations.get(account, {})}
            maximum = int(config.get("maxNum", 1))
            banned = (config.get("banWord") or {}).get(game, "")
            now = time.time()
            cursors, queue = {}, []
            for stream, kind, target, last in subscriptions:
                key = game, kind
                try:
                    if key not in feeds:
                        feeds[key] = await asyncio.to_thread(fetch_news, game, kind)
                    cursors[stream, kind] = last
                    queue.extend(
                        (post_id, stream, kind, target)
                        for post_id, subject, created in feeds[key]
                        if post_id.isdecimal()
                        and int(post_id) > int(last or 0)
                        and 0 <= now - created <= 7200
                        and (not banned or not re.search(banned, subject))
                    )
                except Exception as exc:
                    plugin.ctx.logger.warning(
                        "订阅查询失败 %s/%s %s", game, kind, type(exc).__name__
                    )
            count = 0
            blocked = set()
            for post_id, stream, kind, target in sorted(
                queue, key=lambda item: int(item[0])
            ):
                if count >= maximum:
                    break
                cursor = stream, kind
                if cursor in blocked or int(post_id) <= int(cursors[cursor] or 0):
                    continue
                try:
                    added, new = await self._send_updates(
                        plugin,
                        target,
                        stream,
                        game,
                        kind,
                        cursors[cursor],
                        [(post_id, None)],
                    )
                except Exception as exc:
                    plugin.ctx.logger.warning(
                        "订阅查询失败 %s/%s %s", game, kind, type(exc).__name__
                    )
                    blocked.add(cursor)
                    continue
                if new == cursors[cursor]:
                    blocked.add(cursor)
                cursors[cursor] = new
                count += added
            sent += count
        return sent

    async def tick(
        self,
        plugin,
        only: tuple[str, str, str] | None = None,
        *,
        schedule=None,
        manual_account: str | None = None,
    ) -> int:
        from .hoyo import notes

        with self.store.connection() as db:
            subs = db.execute(
                "SELECT stream,game,kind,target,last FROM subscriptions"
            ).fetchall()
            configs = {
                account: json.loads(raw)
                for account, raw in db.execute("SELECT account,data FROM news_settings")
            }
        news_groups = {}
        activities = {}
        sent = 0
        for stream, game, kind, raw, last in subs:
            target = Target(**json.loads(raw))
            if manual_account is not None and (
                target.account != manual_account or kind == "体力"
            ):
                continue
            if (only and (target.account, game, kind) != only) or not plugin.allowed(
                target
            ):
                continue
            if schedule is not None:
                times, due = schedule
                expr = (
                    DEFAULT_PUSH_TIME
                    if kind == "体力"
                    else times.get(target.account, DEFAULT_PUSH_TIME)
                )
                if not isinstance(expr, str) or expr not in due:
                    continue
            features = {"体力查询"} if kind == "体力" else {"米游社公告", "米游社资讯"}
            if not plugin.enabled_for(target, features):
                continue
            if kind in {"公告", "资讯"}:
                key = target.account, target.group, game
                news_groups.setdefault(key, []).append((stream, kind, target, last))
                continue
            try:
                if kind == "到期活动":
                    now = datetime.now(CN)
                    date = now.date().isoformat()
                    if now.hour < 10 or last == date:
                        continue
                    if game not in activities:
                        activities[game] = await asyncio.to_thread(
                            news.activity_warning,
                            game,
                            self.store.path.parent / "calendar-cache",
                            now,
                        )
                    updates = news.activity_updates(activities[game], date, last or "")
                elif kind == "体力":
                    uid = self.game.required_uid(target, game)
                    label, remaining, total = await notes(
                        self.game.vault, target.owner, game, uid
                    )
                    full = remaining >= total
                    text = (
                        f"{GAMES[game]} · {label}已满（{remaining}/{total}）"
                        if full
                        else ""
                    )
                    updates = [("full" if full else "charging", text)]
                else:
                    continue
                added, _ = await self._send_updates(
                    plugin, target, stream, game, kind, last, updates
                )
                sent += added
            except Exception as exc:
                plugin.ctx.logger.warning(
                    "订阅查询失败 %s/%s %s", game, kind, type(exc).__name__
                )
        return sent + await self._news_tick(plugin, news_groups, configs)
