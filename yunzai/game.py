"""Explicit commands shared by the MaiBot entry point and offline replays."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from weakref import WeakValueDictionary
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import partial

from . import abyss_stats, birthday, theater, strategy
from .public_queries import PublicQueries
from .gacha_link import SETTING as FULL_HISTORY
from .hoyo import MISSING_GAME_UID, Vault, ledger, query_security_message
from .legacy import cookie_guide
from .notes import note_view
from .diary import PATTERN as DIARY_PATTERN, report as diary_report
from .media import MiaoView, calculate
from .showcase import fetch_showcase, provider_for
from .store import CARD_UID, Store, export_pull_id
from .talent_refresh import refresh_talents
from .transport import Target

GAMES = {"gs": "原神", "sr": "星铁", "zzz": "绝区零"}
POOL_LABELS = {
    "301": "角色",
    "302": "武器",
    "200": "常驻",
    "500": "集录",
    "100": "新手",
    "1": "常驻",
    "2": "新手",
    "11": "角色",
    "12": "光锥",
    "21": "角色联动",
    "22": "光锥联动",
}
HELP_PATTERN = r"^(?:/|#)?(?:喵喵)?(?:命令|帮助|菜单|help|说明|功能|指令|使用说明)$|^[#/]?喵喵版本$"
PREFIX = r"[#*/%](?:原神|星铁|绝区零)?"
UID_DELETE = r"(?:删除|解绑)uid[\s+]*[0-9]{0,2}"
UID_ACTION = re.compile(
    rf"绑定(?:uid)?[\s+]*[1-9][0-9]{{7,9}}|{UID_DELETE}|(?:我的)?uid[0-9]{{0,2}}",
    re.I,
)
NOTE_COMMANDS = frozenset(("体力", "树脂", "查询体力", "电量"))
NOTE_PATTERN = re.compile(
    r"^(?!电量$)[#＃井/]*(?P<marker>[*＊※]+|[%％]+)?"
    r"(?P<name>原神|崩坏星穹铁道|星穹铁道|星轨|穹轨|星穹|崩铁|星铁|铁道|绝区零?)?"
    r"(?P<action>体力|树脂|查询体力|电量)$"
)
ACCOUNT_PATTERN = rf"(?i)^{PREFIX}(?:绑定uid|{UID_ACTION.pattern}|(?:体力|c(?:oo)?k(?:ie)?)帮助|(?:检查|我的)?c(?:oo)?k(?:ie)?(?:状态)?|(?:国际服)?绑定c(?:oo)?k(?:ie)?|删除c(?:oo)?k(?:ie)?|签到|(?:原石|星琼)任务|{DIARY_PATTERN})$|^#?{birthday.PATTERN}$|{NOTE_PATTERN.pattern}"
COOKIE_NAME = r"c(?:oo)?k(?:ie)?"
COOKIE_HELP = re.compile(rf"(?:体力|{COOKIE_NAME})帮助[^\r\n]*", re.I)
COOKIE_BIND = re.compile(rf"(?:国际服)?绑定{COOKIE_NAME}", re.I)
COOKIE_QUERY = re.compile(rf"\s*(?:检查|我的)*{COOKIE_NAME}(?:状态)*", re.I)
ACCOUNT_PATTERN += rf"|^(?:原神|星铁|绝区零)?(?:绑定uid|{UID_DELETE}|(?:我的|删除){COOKIE_NAME})$|^{COOKIE_HELP.pattern}$"
ACCOUNT_PATTERN += rf"|^{PREFIX}{COOKIE_QUERY.pattern}$|^#{COOKIE_HELP.pattern}$"
REFRESH = r"(?:(?:刷新|更新)(?:全部)?面板|(?:全部)?面板更新|获取游戏角色详情)"
ROSTER_ALIAS = r"(?:[五四45]星)?(?:角色|查询|查询角色|角色查询|人物)"
ROSTER_UID = r"(?i:uid)?[+＋]?(?:18\d{8}|[1-9]\d{8})"
STAT_ALIAS = r"(?:我的)?[风岩雷草水火冰]*(?:武器|角色|练度|[五四45]星)+(?:汇总|统计|列表)(?:force|[五四45]星)?"
THEATER_STAT_EXPLICIT = r"202\d{3}(?:幻想真境剧诗|幻想|真境|剧诗)练度统计"
TALENT_LIST = r"(?:我的)?(?:今日|今天|明日|明天|周[一二三四五六日1-7])?(?:[五四45]星)?(?:技能|天赋)+(?:汇总|统计|列表)?"
TODAY_MATERIAL = re.compile(
    r"(?P<label>(?:今日|今天|每日|我的|明天|明日|周[1-7一二三四五六日])*"
    r"(?:素材|材料|天赋))(?P<suffix>[ |0-9]*)"
)
TODAY_TALENT_OVERLAP = re.compile(r"(?:我的)?(?:今日|今天|明日|明天|周.*)?天赋")
SUNDAY_MATERIAL = "今天周日，全部素材都可以刷哦~"
BARE_PANEL = re.compile(
    r"(?P<name>[^#*/%]{1,32}?)\s*"
    r"(?P<mode>详细|详情|面板|面版|圣遗物|遗器|武器[1-7]?|伤害[1-9]\d*|伤害)"
    r"(?:\s*(?P<uid>[1-9]\d{8,9}))?"
    r"(?:\s*(?P<change>换.{1,120}))?"
)
BARE_TALENT_LIST = re.compile(rf"{TALENT_LIST}(?:\s*[1-9]\d{{7,9}})?")
COLLECTION = rf"(?:喵喵(?:角色|查询)|(?:喵喵|面板)?练度统计|{ROSTER_ALIAS}|{STAT_ALIAS}|{TALENT_LIST}|[五四45]星(?:列表)?|圣遗物列表|遗器列表)"
TALENT_REFRESH = r"(?:强制)?(?:刷新|更新)(?:所有|角色)*(?:天赋|技能|行迹)"
MYS_REFRESH = rf"(?:米游社|mys){REFRESH}"
PROFILE_EXTRA = rf"(?:.{{1,50}}换.{{1,120}}|(?:角色|换|更换)?面[板版]帮助|(?:加载|重新加载|重载)面板|{COLLECTION}|{theater.PATTERN}|{TALENT_REFRESH}|{MYS_REFRESH}|{REFRESH})(?:\s*\d{{8,10}})?"
PROFILE_PATTERN = rf"^{PREFIX}(?:{PROFILE_EXTRA}|删除(?:全部面板|面板数据|面板)(?:\s*\d{{8,10}})?|(?:敌人|怪物)等级\s*\d{{1,3}}\s*|(?:更新|刷新)(?:全部)?面板|(?:面板|角色面板|面板角色)(?:列表)?(?:\s*\d{{8,10}})?|.{{1,32}}?(?:详细|详情|面板|面版|圣遗物|遗器|武器[1-7]?|伤害\d{{0,2}}|图鉴|资料|材料|养成材料|天赋|技能|行迹|命座|命之座|星魂)(?:\s*\d{{8,10}})?)$"
PROFILE_PATTERN += rf"|^{PREFIX}(?:{strategy.MATERIAL_PATTERN}|{ROSTER_UID})$|^(?i:uid)[+＋]?(?:18\d{{8}}|[1-9]\d{{8}})$"
PROFILE_PATTERN += rf"|^#(?:原神)?{TODAY_MATERIAL.pattern}$"
ORIGINAL_LOG_POOLS = (
    r"抽卡|抽奖|角色联动|武器联动|光锥联动|角色|武器|集录|常驻|up|新手|光锥"
)
ORIGINAL_LOG = rf"(?:全部)?(?:{ORIGINAL_LOG_POOLS}|全部)池*(?:记录|祈愿|分析)"
ORIGINAL_COUNT = rf"(?:{ORIGINAL_LOG_POOLS})池*统计"
MIAO_LOG = r"(?:抽卡|抽奖|角色|武器|光锥|常驻|集录|up)池?(?:记录|祈愿|分析)"
MIAO_COUNT = r"(?:抽卡|抽奖|角色|武器|光锥|常驻|集录|up)池?统计"
HISTORY_PATTERN = rf"^{PREFIX}(?:{FULL_HISTORY}|(?:强制)?(?:导入|导出)记录(?:json)?(?:v[234])?|(?:喵喵)?(?:全部|抽卡|抽奖|角色联动|武器联动|光锥联动|角色|武器|集录|常驻|up|新手|版本|光锥)(?:池)?(?:全部)?(?:记录|祈愿|分析|统计)|记录帮助|抽卡帮助)$"
HISTORY_PATTERN += rf"|^#?{FULL_HISTORY}$"
HISTORY_PATTERN += r"|^#?(?:记录|抽卡|安卓|苹果|电脑|pc|ios)帮助$"
HISTORY_PATTERN += rf"|^[#*/%]?(?:原神|星铁)?(?:{ORIGINAL_LOG}|{ORIGINAL_COUNT})$"
HISTORY_PATTERN += r"|^(?:原神|星铁)?(?:强制)?(?:导入|导出)记录(?:json)?(?:v[234])?$"


@dataclass
class Card:
    title: str
    subtitle: str
    rows: list[tuple[str, str]]


@dataclass
class Export:
    uid: str
    data: dict

    @property
    def record_count(self) -> int:
        if "list" in self.data:
            return len(self.data["list"])
        return sum(
            len(account["list"])
            for section in ("hk4e", "hkrpg")
            for account in self.data.get(section, [])
        )


@dataclass
class Awaiting:
    kind: str
    game: str
    expires: float
    subject: str = ""


def export_wishes(game: str, uid: str, rows: list[dict], cmd: str) -> Export:
    """Build a single-UID archive, retaining legacy data when metadata is unknown."""
    zone = next(
        (row["_archive_timezone"] for row in rows if "_archive_timezone" in row),
        {"6": -5, "7": 1}.get(uid[0], 8),
    )
    lang = next(
        (row["_archive_lang"] for row in rows if row.get("_archive_lang")),
        next((row["lang"] for row in rows if row.get("lang")), "zh-cn"),
    )
    ids = {row["id"] for row in rows}
    exported = []
    for row in wish_item_details(game, rows):
        record = {
            key: value for key, value in row.items() if not key.startswith("_archive_")
        }
        expanded = export_pull_id(record["id"])
        if expanded not in ids:
            record["id"] = expanded
        if game == "sr":
            record.pop("uigf_gacha_type", None)
        exported.append(record)
    exported.sort(key=lambda row: row["id"])
    pools = {row["gacha_type"] for row in rows}
    timestamp = int(time.time())
    info = {
        "export_time": datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8))).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "export_timestamp": timestamp,
        "export_app": "maibot-yunzai",
        "export_app_version": "0.1.0",
    }
    collaboration = game == "sr" and bool(pools & {"21", "22"})
    if game == "gs" and cmd.endswith(("v2", "v3")):
        version = "v3.0" if cmd.endswith("v3") or "500" in pools else "v2.3"
        info.update(uid=uid, lang=lang, region_time_zone=zone, uigf_version=version)
        return Export(uid, {"info": info, "list": exported})
    if game == "sr" and cmd.endswith("v2") and not collaboration:
        info.update(uid=uid, lang=lang, region_time_zone=zone, srgf_version="v1.0")
        return Export(uid, {"info": info, "list": exported})
    info["version"] = "v4.1" if collaboration else "v4.0"
    section = "hk4e" if game == "gs" else "hkrpg"
    return Export(
        uid,
        {
            "info": info,
            section: [{"uid": uid, "lang": lang, "timezone": zone, "list": exported}],
        },
    )


def wish_item_details(game: str, rows: list[dict]) -> list[dict]:
    """Fill omitted display fields or legacy item IDs using the pinned catalog."""
    fields = ("item_id", "name", "rank_type", "item_type")
    incomplete = [row for row in rows if any(not row.get(field) for field in fields)]
    keys = sorted({row.get("item_id") or row["name"] for row in incomplete})
    if not keys:
        return rows
    try:
        items = calculate("items", game=game, ids=keys)
    except ValueError:
        return rows
    result = []
    for row in rows:
        item = items.get(row.get("item_id") or row.get("name"))
        if item:
            row = {
                **item,
                **{
                    key: value
                    for key, value in row.items()
                    if key not in fields or value
                },
            }
        result.append(row)
    return result


def uses_genshin_count(cmd: str, miao_stat: bool) -> bool:
    """Select the original genshin statistics page when Miao does not own the alias."""
    return bool(re.fullmatch(ORIGINAL_COUNT, cmd)) and not (
        miao_stat and re.fullmatch(MIAO_COUNT, cmd)
    )


def genshin_log_mode(cmd: str, miao_stat: bool) -> str | None:
    """Resolve the original history page after checking Miao's optional aliases."""
    if miao_stat and re.fullmatch(MIAO_LOG, cmd):
        return None
    if re.fullmatch(ORIGINAL_LOG, cmd):
        return "recordAllLog" if "全部" in cmd else "recordLog"
    return None


def split_game(text: str) -> tuple[str, str]:
    game = "sr" if text.startswith("*") else "zzz" if text.startswith("%") else "gs"
    text = text.lstrip("#*/%")
    for key, name in GAMES.items():
        if text.startswith(name):
            return key, text[len(name) :]
    return game, text


def note_command(text: str) -> tuple[str, str] | None:
    """Resolve a fixed daily-note alias without changing other game commands."""
    match = NOTE_PATTERN.fullmatch(text)
    if not match:
        return None
    name, marker, action = match["name"], (match["marker"] or "")[:1], match["action"]
    if action == "电量" or name in {"绝区", "绝区零"}:
        game = "zzz"
    elif name == "原神":
        game = "gs"
    elif name or marker in {"*", "＊", "※"}:
        game = "sr"
    else:
        game = "zzz" if marker in {"%", "％"} else "gs"
    return game, action


def material_day(cmd: str) -> int:
    """Resolve the requested weekday using the Genshin 04:00 reset."""
    requested = re.search(r"周([1-7一二三四五六日])", cmd)
    if requested:
        token = requested[1]
        return int(token) - 1 if token.isdigit() else "一二三四五六日".index(token)
    day = (datetime.now(timezone(timedelta(hours=8))) - timedelta(hours=4)).weekday()
    return (day + 1) % 7 if re.search(r"明天|明日", cmd) else day


def is_roster_command(cmd: str) -> bool:
    return (
        cmd in {"喵喵角色", "喵喵查询"}
        or re.fullmatch(ROSTER_ALIAS, cmd) is not None
        or re.fullmatch(r"[五四45]星", cmd) is not None
    )


class Game:
    def __init__(self, store: Store):
        self.store = store
        self.vault = Vault(store)
        self.public_queries = PublicQueries(self.vault)
        self.pending: dict[tuple, Awaiting] = {}
        self.full_history: dict[str, float] = {}
        self.showcase_cooldowns: dict[tuple[str, str], tuple[str, float]] = {}
        self.showcase_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self.workers = asyncio.Semaphore(3)
        self.backfill_diary: (
            Callable[[str, str, str, str, list[tuple[int, int]], datetime], None] | None
        ) = None
        self.change_parser: Callable[[str, dict], Awaitable[dict | None]] | None = None
        self.profile_server: Callable[[str], str] = lambda game: "0"
        self.team_calc: Callable[[], bool] = lambda: False
        self.comma_group: Callable[[], int] = lambda: 3
        self.theater_source: Callable[[], int] = lambda: 4
        self.not_released_data: Callable[[], bool] = lambda: False
        self.rosters: dict[tuple[str, str, str], tuple[float, dict]] = {}
        self.roster_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        from .community import Community

        self.community = Community(self)

    async def ready_profile(self, game: str, uid: str, char_id: str) -> dict | None:
        """Return a build accepted by the same Avatar checks as Player.getProfile."""
        row = self.store.avatars(game, uid).get(char_id)
        if row and await self.calc("profileReady", game=game, avatar=row):
            return row
        return None

    async def refresh_showcase(self, game: str, uid: str) -> list[str] | None:
        """Update public builds once per provider TTL, including concurrent queries."""
        key = game, uid
        lock = self.showcase_locks.setdefault(key, asyncio.Lock())
        async with lock:
            selection = self.profile_server(game)
            provider = provider_for(game, uid, selection)
            cached_provider, deadline = self.showcase_cooldowns.get(key, ("", 0))
            if cached_provider == provider and deadline > time.monotonic():
                return None
            async with self.workers:
                avatars, ttl, header = await asyncio.to_thread(
                    fetch_showcase, game, uid, selection
                )
            if avatars:
                self.store.save_avatars(
                    game,
                    uid,
                    avatars,
                    profile_time=time.time_ns() // 1_000_000,
                    header=header,
                )
            self.showcase_cooldowns[key] = provider, time.monotonic() + ttl
            return list(avatars)

    async def mys_avatars(self, client, game: str, uid: str) -> dict:
        """Read the authorized roster and normalize it with the pinned Miao adapter."""
        if game == "gs":
            payload = await client.get_genshin_detailed_characters(
                int(uid), return_raw_data=True
            )
        else:
            from genshin import Game as HoyoGame, utility

            payload = await client.request_game_record(
                "avatar/info",
                game=HoyoGame.STARRAIL,
                params={
                    "role_id": int(uid),
                    "server": utility.recognize_starrail_server(int(uid)),
                    "need_wiki": "true",
                },
            )
        if not payload.get("list" if game == "gs" else "avatar_list"):
            return {}
        return await self.calc("normalizeMys", game=game, payload=payload)

    async def recent_roster(
        self, target: Target, game: str, uid: str, ttl: float
    ) -> dict:
        """Refresh owned builds with a scoped cache shared by cards and roster views."""
        if not uid or uid not in self.vault.uids(target.owner, game):
            return {}
        key = (target.owner, game, uid)
        lock = self.roster_locks.setdefault(key, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            self.rosters = {k: v for k, v in self.rosters.items() if now - v[0] < 3600}
            cached, rows = self.rosters.get(key, (0, {}))
            if cached and now - cached < ttl:
                return rows
            try:
                fresh = await self.mys_avatars(
                    self.vault.client(target.owner, game, uid), game, uid
                )
                rows = fresh
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "角色列表刷新失败 %s", type(error).__name__
                )
                return rows
            self.rosters[key] = (now, rows)
            return rows

    async def collection_roster(self, target: Target, game: str, uid: str) -> dict:
        """Refresh only this requester's stale official talents for statistics."""
        if (
            target.data_user and target.data_user != target.user
        ) or uid not in self.vault.uids(target.owner, game):
            return {}
        fresh = await self.recent_roster(target, game, uid, 120)
        key = (target.owner, game, uid)
        lock = self.roster_locks.setdefault(key, asyncio.Lock())
        async with lock:
            saved = self.store.avatars(game, uid)
            stale = {}
            now = time.time_ns() // 1_000_000
            for role_id, row in {**saved, **fresh}.items():
                previous = saved.get(role_id) or {}
                talent = previous.get("talent") or row.get("talent")
                if not isinstance(talent, dict):
                    talent = {}
                stamp = previous.get("_talent") or previous.get("_time")
                if talent and type(stamp) is int and 0 <= now - stamp <= 3_600_000:
                    continue
                promote = row.get("promote") or previous.get("promote") or 6
                max_level = {1: 1, 2: 2, 3: 4, 4: 6, 5: 8}.get(promote, 10)
                keys = "aeq" if game == "gs" else "aeqt"
                if talent and all(
                    type(talent.get(key)) is int and talent[key] >= max_level
                    for key in keys
                ):
                    continue
                stale[role_id] = {**previous, **row}
            if stale:
                try:
                    client = self.vault.client(target.owner, game, uid)
                    await refresh_talents(self.store, client, game, uid, stale)
                except Exception as error:
                    logging.getLogger(__name__).warning(
                        "角色统计天赋刷新失败 %s", type(error).__name__
                    )
                saved = self.store.avatars(game, uid)
        return {
            role_id: (
                {
                    **row,
                    "talent": {**(row.get("talent") or {}), **saved[role_id]["talent"]},
                }
                if saved.get(role_id, {}).get("_talent")
                and saved[role_id].get("talent")
                else row
            )
            for role_id, row in fresh.items()
        }

    def expect(self, target: Target, kind: str, game: str, subject: str = "") -> None:
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v.expires > now}
        self.pending[target.conversation] = Awaiting(
            kind, game, now + (120 if kind in {"file", "uid"} else 180), subject
        )

    def required_uid(self, target: Target, game: str) -> str:
        uids = self.store.bindings(target.owner, game)
        if not uids:
            raise ValueError(MISSING_GAME_UID)
        return uids[0]

    def profile_uid(self, target: Target, game: str, sender_card: str) -> str:
        """Read the current public showcase UID, then try the sender's group card."""
        if target.group and (match := CARD_UID.search(sender_card)):
            uids = self.store.bindings(target.owner, game)
            return uids[0] if uids else match[0]
        return self.required_uid(target, game)

    async def calc(self, operation: str, **kwargs):
        if operation in {"panel", "rankRows"} and "teamCalc" not in kwargs:
            kwargs["teamCalc"] = self.team_calc()
        if operation in {"grow", "growInventory"} and (group := self.comma_group()) != 3:
            kwargs.setdefault("commaGroup", group)
        async with self.workers:
            return await asyncio.to_thread(calculate, operation, **kwargs)

    async def account(self, target: Target, game: str, cmd: str):
        owner = target.owner
        if re.fullmatch(birthday.PATTERN, cmd):
            return birthday.collect(self.vault, owner, self.required_uid(target, "gs"))
        if cmd.lower() == "绑定uid":
            self.expect(target, "uid", game)
            return f"请发送绑定的{GAMES[game]}uid"
        if COOKIE_HELP.fullmatch(cmd):
            return f"Cookie绑定配置教程：{cookie_guide(self.store, target.account)}\n获取Cookie后【私聊发送】进行绑定"
        if re.fullmatch(rf"{COOKIE_NAME}代码", cmd, re.I):
            if target.group:
                return "请私聊机器人发送【#CK代码】，查看本人账号绑定流程。"
            return (
                "绑定本人账号请先在此私聊发送【#绑定CK】，根据回复完成米游社授权，"
                "再将本人 Cookie 发到此私聊。完成后发送【#检查CK】查看状态。"
                "\n国际服请发送【#国际服绑定CK】。仅查询公开展柜可用【#绑定UID】。"
            )
        if COOKIE_QUERY.fullmatch(cmd):
            if target.group:
                return "请私聊查看"
            uids = self.vault.uids(owner, game)
            selected = next(iter(self.store.bindings(owner, game)), "")
            if re.fullmatch(rf"我的{COOKIE_NAME}", cmd, re.I):
                if not uids:
                    return "当前尚未绑定Cookie"
                return "当前绑定Cookie\nuid：" + (selected if selected in uids else uids[0])
            if not uids:
                return f"\n未绑定CK，当前绑定uid：{selected or '无'}"
            statuses = []
            for uid in uids:
                try:
                    status = await self.vault.check(owner, game, uid)
                except Exception:
                    status = "暂时无法核验"
                marker = "☑" if len(uids) > 1 and uid == selected else ""
                statuses.append(f"{marker}UID {uid}：{status}")
            if len(uids) > 1:
                uid_command = {"gs": "#uid", "sr": "*uid", "zzz": "%uid"}[game]
                statuses.append(
                    f"当前生效uid：{selected or '无'}\n通过【{uid_command}】命令可查看并切换UID"
                )
            return "\n".join(statuses)
        if UID_ACTION.fullmatch(cmd):
            from .uid_list import uid_list_view

            number = re.search(r"[0-9]+$", cmd)
            delete = cmd.startswith(("删除", "解绑"))
            if cmd.startswith("绑定"):
                target = replace(target, data_user="")
                self.store.bind(target.owner, game, number[0])
            elif number:
                target = replace(target, data_user="")
                self.store.change_numbered_binding(
                    target.owner, game, int(number[0]), delete=delete
                )
            elif delete:
                return "删除uid请带上序号\n例如：#删除uid1\n发送【#uid】可查看绑定的uid以及对应的序号"
            return uid_list_view(self.store, target)
        if COOKIE_BIND.fullmatch(cmd):
            if not target.group:
                self.expect(
                    target, "cookie-os" if cmd.startswith("国际服") else "cookie", game
                )
            return f"请【私聊】发送米游社Cookie，获取教程：\n{cookie_guide(self.store, target.account)}"
        if cmd in NOTE_COMMANDS:
            if cmd == "电量":
                game = "zzz"
            uids = self.vault.uids(owner, game)
            if game == "zzz":
                uids = (self.store.bindings(owner, game) or uids)[:1]
            if not uids:
                uids = [self.required_uid(target, game)]

            async def reports():
                for uid in uids:
                    try:
                        yield await note_view(self.vault, owner, game, uid)
                    except ValueError as error:
                        if type(error) is ValueError and str(error).startswith(
                            "这个 UID"
                        ):
                            yield str(error)
                        else:
                            yield f"UID {uid} 便笺查询失败，请检查米游社授权"
                    except Exception as error:
                        hint = query_security_message(error)
                        yield (
                            f"UID {uid} {hint}"
                            if hint
                            else f"UID {uid} 便笺查询失败，请检查米游社授权或服务连通性"
                        )

            return reports()
        if "星琼" in cmd:
            game = "sr"
        if re.fullmatch("删除" + COOKIE_NAME, cmd, re.I):
            selected = next(iter(self.store.bindings(owner, game)), "")
            if not selected:
                return "删除失败：当前尚未绑定Cookie"
            if self.vault.delete(owner, game, selected):
                return f"绑定Cookie已删除\nUID：{selected}"
            return f"删除失败：当前的UID{selected}无CK信息"
        uid = self.required_uid(target, game)
        if game in {"gs", "sr"} and re.fullmatch(DIARY_PATTERN, cmd):
            backfill = (
                partial(self.backfill_diary, owner, target.account, game, uid)
                if self.backfill_diary is not None
                else None
            )
            return await diary_report(
                self.vault, owner, target.account, game, uid, cmd, backfill=backfill
            )
        if cmd == "签到":
            reward = await self.vault.client(owner, game, uid).claim_daily_reward()
            return "签到成功" + (
                f" · {reward.name} × {reward.amount}" if reward else ""
            )
        if cmd in {"原石札记", "札记", "账本"}:
            return Card(
                GAMES[game] + "账本", uid, await ledger(self.vault, owner, game, uid)
            )
        return None

    async def parse_profile_change(
        self, game: str, cmd: str, *, aliases: dict[str, dict[str, str]] | None = None
    ) -> dict | None:
        """Recognize a change only when the fixed parser understands a modifier."""
        text = ("#星铁" if game == "sr" else "#") + cmd
        if self.change_parser is None:
            spec = await self.calc("parseChange", text=text, aliases=aliases or {})
        else:
            spec = await self.change_parser(text, aliases or {})
        return spec if spec and spec.get("change") else None

    async def changed_profile(
        self,
        target: Target,
        game: str,
        cmd: str,
        *,
        change_enabled: bool = True,
        detail_enabled: bool = True,
        not_released_data: bool = False,
        change_spec: dict | None = None,
        change_aliases: dict[str, dict[str, str]] | None = None,
        mentioned_user: str = "",
        sender_card: str = "",
    ):
        """Calculate a temporary build from the requested showcase snapshots."""
        text = ("#星铁" if game == "sr" else "#") + cmd
        spec = change_spec
        if spec is None:
            if change_aliases is None:
                change_aliases = self.store.character_aliases(target.account)
            spec = await self.parse_profile_change(game, cmd, aliases=change_aliases)
        if not spec:
            return None
        if not change_enabled:
            return "面板替换功能已禁用..."
        if not detail_enabled:
            return None
        game = spec["game"]
        uid = spec["uid"]
        if not uid and mentioned_user and target.group:
            owner = replace(target, data_user=mentioned_user).owner
            bindings = self.store.bindings(owner, game)
            if not bindings:
                return "对方尚未绑定该游戏的UID"
            uid = bindings[0]
        if not uid:
            uid = self.profile_uid(target, game, sender_card)
        if spec.get("isCustom"):
            return "自定义角色暂不支持此功能"
        if spec.get("isRelease") is False and not spec.get("isTraveler") and not not_released_data:
            return "未实装角色面板已禁用..."
        uids = {uid}
        uids.update(
            part["uid"]
            for part in spec["change"].values()
            if isinstance(part, dict) and part.get("uid")
        )
        snapshots = {account: self.store.avatars(game, account) for account in uids}
        row = await self.calc("change", game=game, uid=uid, spec=spec, snapshots=snapshots)
        if not row:
            return "未能获取角色面板，请先更新面板"
        mode = spec.get("mode") or "面板"
        index = re.search(r"\d+$", mode)
        view = (
            "dmg"
            if mode.startswith("伤害")
            else "artis" if mode in {"遗器", "圣遗物"} else "profile"
        )
        enemy_level = self.store.enemy_level(target.owner) if game == "gs" else 80
        team_calc = self.team_calc()
        damage_index = int(index[0]) if index else None
        if damage_index is not None:
            await self.check_damage_index(
                game, row, spec.get("name") or str(spec["char"]),
                damage_index, enemy_level, team_calc,
            )
        return MiaoView(
            view,
            {
                "uid": uid,
                "game": game,
                "avatar": row,
                "changeText": text,
                "index": damage_index,
                "enemyLv": enemy_level,
                "teamCalc": team_calc,
            },
        )

    async def check_damage_index(
        self, game: str, avatar: dict, name: str, index: int, enemy_level: int, team_calc: bool
    ) -> None:
        """Report the model's existing damage selection range before rendering."""
        panel = await self.calc(
            "panel", game=game, avatar=avatar, enemyLv=enemy_level, teamCalc=team_calc
        )
        damage_count = len(panel["damage"])
        if max(index, 1) > damage_count:
            raise ValueError(f"序号输入错误：{name}最多只支持{damage_count}种伤害计算哦")

    def profile_update_times(self, game: str, uid: str) -> dict[str, str]:
        return {
            kind: datetime.fromtimestamp(stamp / 1000, timezone(timedelta(hours=8))).strftime(
                "%m-%d %H:%M"
            )
            for kind, stamp in self.store.player_profile_times(game, uid).items()
        }

    def collection(
        self,
        game: str,
        uid: str,
        cmd: str,
        fresh: dict | None = None,
        *,
        daily_material_day: int | None = None,
    ):
        """Select the character collection and the in-game reset day."""
        avatars = self.store.avatars(game, uid)
        for cid, live in (fresh or {}).items():
            saved = avatars.get(cid) or {}
            detail = {**saved, **live}
            for field in ("weapon", "artis", "mysArtis"):
                if not live.get(field) and saved.get(field):
                    detail[field] = saved[field]
            if saved.get("talent") and isinstance(saved["talent"], dict):
                detail["talent"] = {
                    **saved["talent"], **(live.get("talent") or {}),
                }
            avatars[cid] = detail
        if not avatars:
            return f"查询失败，暂未获得#{uid}角色数据，请绑定CK或 #更新面板"
        day = material_day(cmd) if daily_material_day is None else daily_material_day
        if daily_material_day is not None:
            mode = "today"
        elif cmd in {"圣遗物列表", "遗器列表"}:
            mode = "artisList"
        elif "天赋" in cmd or "技能" in cmd:
            mode = "talentStats"
        elif is_roster_command(cmd):
            mode = "roster"
        else:
            mode = "stats"
        elements = dict(
            zip(
                "风岩雷草水火冰",
                ("anemo", "geo", "electro", "dendro", "hydro", "pyro", "cryo"),
            )
        )
        return MiaoView(
            mode,
            {
                "game": game,
                "uid": uid,
                "avatars": avatars,
                "header": self.store.player_header(game, uid),
                "updateTime": self.profile_update_times(game, uid),
                "week": day,
                "talentDay": (day + 1 if re.search("周|今|明", cmd) else 0),
                "star": (
                    5
                    if re.search("[五5]星", cmd)
                    else 4 if re.search("[四4]星", cmd) else 0
                ),
                "elements": [
                    v for k, v in elements.items() if game == "gs" and k in cmd
                ],
            },
        )

    async def profile_list(
        self,
        target: Target,
        game: str,
        uid: str,
        group_rank: bool,
        limit: int,
        updated: list[str] | None = None,
        source: str | None = None,
    ) -> MiaoView | str:
        """Refresh missing builds once, then list complete showcase profiles."""
        avatars = self.store.avatars(game, uid)
        data = await self.calc("profileListData", game=game, avatars=avatars)
        if not data["ids"] and updated is None:
            try:
                await self.refresh_showcase(game, uid)
            except (OSError, ValueError) as error:
                logging.getLogger(__name__).warning("展柜读取失败 %s", type(error).__name__)
            avatars = self.store.avatars(game, uid)
            data = await self.calc("profileListData", game=game, avatars=avatars)
        if not data["ids"]:
            return f"本地暂无 UID {uid} 的面板数据，请确认已公开游戏展柜。"
        avatars = {char_id: avatars[char_id] for char_id in data["ids"]}
        rank = {}
        self.community.rankings.record_uid_owner(target, uid, uid in self.vault.uids(target.owner, game))
        if group_rank and target.group:
            self.community.rankings.observe(target, game, uid, avatars)
            rank = await self.community.rankings.badges(
                self, target, game, uid, set(avatars), limit
            )
        return MiaoView(
            "list",
            {
                "uid": uid,
                "game": game,
                "avatars": avatars,
                "updated": updated or [],
                "source": source or data["source"] or "Enka.Network",
                "updateTime": {
                    **data["updateTime"],
                    **self.profile_update_times(game, uid),
                },
                **rank,
            },
        )

    async def refresh_list(
        self, target: Target, game: str, uid: str, group_rank: bool, rank_limit: int,
    ):
        refreshed = await self.refresh_showcase(game, uid)
        if refreshed is None:
            return "展柜仍在冷却，请稍后再刷新"
        if not refreshed:
            return "没有可保存的展柜角色"
        return await self.profile_list(
            target, game, uid, group_rank, rank_limit, refreshed
        )

    async def local_artifact_list(self, game: str, uid: str):
        """Use complete local builds for scoring without a roster or showcase request."""
        avatars = self.store.avatars(game, uid)
        data = await self.calc("profileListData", game=game, avatars=avatars, requireArtis=True)
        if data["ids"]:
            return MiaoView("artisList", {
                "uid": uid, "game": game,
                "avatars": {character: avatars[character] for character in data["ids"]},
            })

        async def help_view():
            from .media import asset_bytes

            item = "遗器" if game == "sr" else "圣遗物"
            yield f"请先获取角色面板数据后再查看{item}列表..."
            yield await asyncio.to_thread(asset_bytes, "character/imgs/help.jpg")

        return help_view()

    async def clear_profile(self, game: str, uid: str) -> None:
        key = (game, uid)
        lock = self.showcase_locks.setdefault(key, asyncio.Lock())
        async with lock:
            with self.store.connection(True) as db:
                for table in ("avatars", "rank_users", "rank_members", "rank_cache"):
                    db.execute(f"DELETE FROM {table} WHERE game=? AND uid=?", key)
            self.showcase_cooldowns.pop(key, None)
            self.rosters = {
                cache_key: entry for cache_key, entry in self.rosters.items()
                if cache_key[1:] != key
            }

    async def profile(
        self,
        target: Target,
        game: str,
        cmd: str,
        admin: bool = False,
        group_rank: bool = True,
        rank_limit: int = 15,
        *,
        detail_enabled: bool = True,
        change_enabled: bool = True,
        wiki_enabled: bool = True,
        talent_enabled: bool = True,
        not_released_data: bool = False,
        change_spec: dict | None = None,
        change_aliases: dict[str, dict[str, str]] | None = None,
        mentioned_user: str = "",
        sender_card: str = "",
    ):
        if game == "zzz":
            raise ValueError("当前面板支持原神和星铁")
        if re.fullmatch(r"(?:角色|换|更换)?面[板版]帮助", cmd):
            from .media import asset_bytes

            return await asyncio.to_thread(asset_bytes, "character/imgs/help.jpg")
        if "换" in cmd:
            return await self.changed_profile(
                target, game, cmd, change_enabled=change_enabled,
                detail_enabled=detail_enabled,
                not_released_data=not_released_data,
                change_spec=change_spec,
                change_aliases=change_aliases,
                mentioned_user=mentioned_user,
                sender_card=sender_card,
            )
        level = re.fullmatch(r"(?:敌人|怪物)等级\s*(\d{1,3})", cmd)
        if level:
            enemy_level = self.store.enemy_level(target.owner, int(level[1]))
            return f"敌人等级已经设置为{enemy_level}"
        if daily := TODAY_MATERIAL.fullmatch(cmd):
            label = daily["label"]
            explicit = re.search(r"(?:18|[1-9])[0-9]{8}", daily["suffix"])
            # The profile app handles its overlapping talent queries before wiki.
            if not TODAY_TALENT_OVERLAP.fullmatch(label):
                if game != "gs":
                    return None
                day = material_day(label)
                if day == 6:
                    return SUNDAY_MATERIAL
                uid = explicit[0] if explicit else next(
                    iter(self.store.bindings(target.owner, game)), ""
                )
                if not uid:
                    return "请先#绑定uid"
                fresh = await self.recent_roster(target, game, uid, 120)
                return self.collection(game, uid, label, fresh, daily_material_day=day)
            if not re.fullmatch(TALENT_LIST, label):
                # Compound weekly talent aliases also belong to the profile app.
                label = f"周{material_day(label) + 1}天赋"
            cmd = f"{label} {explicit[0]}" if explicit else label
        matched = re.search(r"([1-9]\d{7,9})$", cmd)
        uid = matched[1] if matched else ""
        if re.fullmatch(ROSTER_UID, cmd):
            cmd = "喵喵查询"
        elif matched:
            cmd = cmd[: matched.start()].strip()
        if cmd in {"圣遗物列表", "遗器列表"}:
            if cmd == "遗器列表":
                game = "sr"
            uid = uid or self.profile_uid(target, game, sender_card)
            return await self.local_artifact_list(game, uid)
        if cmd in {"删除全部面板", "删除面板", "删除面板数据"}:
            owned = self.vault.uids(target.owner, game)
            if not owned and not admin:
                return "目前仅允许绑定CK用户删除自己UID的面板数据，请联系Bot主人删除..."
            if not uid:
                uid = self.required_uid(target, game)
                return f"你确认要删除面板数据吗？ 请回复 #删除面板{uid} 以删除面板数据"
            if not admin and uid not in owned:
                return "仅允许删除自己的UID数据"
            await self.clear_profile(game, uid)
            return f"UID{uid}的本地数据已删除，排名数据已清除..."
        material_request = None
        if (
            not re.fullmatch(COLLECTION, cmd)
            and not cmd.endswith("养成材料")
            and re.fullmatch(strategy.MATERIAL_PATTERN, cmd)
        ):
            material_request = game, cmd
            cmd = re.sub(r"(?:突破|素材|培养)$", "材料", cmd.removeprefix("更新"))
        if game == "gs" and re.fullmatch(theater.PATTERN, cmd):
            uid = uid or self.required_uid(target, game)
            fresh = await self.collection_roster(target, game, uid)
            result = self.collection(game, uid, "练度统计", fresh)
            if isinstance(result, MiaoView):
                try:
                    rules = await asyncio.to_thread(
                        theater.season,
                        self.store.path.parent / "theater",
                        cmd[:6],
                        self.theater_source(),
                    )
                except theater.TheaterError as error:
                    return str(error)
                result.values.update(
                    theater=rules, forwardText=theater.description(rules)
                )
            return result
        if re.fullmatch(COLLECTION, cmd):
            uid = uid or self.required_uid(target, game)
            fresh = (
                await self.recent_roster(target, game, uid, 120)
                if is_roster_command(cmd)
                else await self.collection_roster(target, game, uid)
            )
            view = self.collection(game, uid, cmd, fresh)
            if (
                isinstance(view, MiaoView)
                and view.mode == "roster"
                and uid in self.vault.uids(target.owner, game)
            ):
                view.values["isSelfCookie"] = True
                from genshin import utility

                server = (
                    utility.recognize_genshin_server
                    if game == "gs"
                    else utility.recognize_starrail_server
                )
                try:
                    client = self.vault.client(target.owner, game, uid)
                    index = await client.request_game_record(
                        "index",
                        game=client.default_game,
                        params={"role_id": int(uid), "server": server(int(uid))},
                    )
                    view.values["index"] = {
                        key: index[key]
                        for key in ("role", "stats", "homes", "world_explorations")
                        if key in index
                    }
                except Exception as error:
                    logging.getLogger(__name__).warning(
                        "角色战绩概要读取失败 %s", type(error).__name__
                    )
            return view
        if re.fullmatch(TALENT_REFRESH, cmd):
            uid = uid or self.required_uid(target, game)
            client = self.vault.client(target.owner, game, uid)
            label, query = (
                ("行迹", "【*练度统计】")
                if game == "sr"
                else ("天赋", "【#练度统计】【#天赋统计】")
            )
            try:
                avatars = await self.mys_avatars(client, game, uid)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "角色天赋名册读取失败 %s", type(error).__name__
                )
                avatars = {}
            known = self.store.avatars(game, uid)
            count = await refresh_talents(
                self.store, client, game, uid, {**known, **avatars}
            )
            if not count:
                return f"角色{label}未能更新..."
            return f"角色{label}更新成功，共{count}个角色\n你现在可以通过{query}来查看角色信息了..."
        if re.fullmatch(MYS_REFRESH, cmd):
            uid = uid or self.required_uid(target, game)
            client = self.vault.client(target.owner, game, uid)
            avatars = await self.mys_avatars(client, game, uid)
            if not avatars:
                return "当前没有可更新的角色"
            self.store.save_avatars(
                game, uid, avatars, profile_time=time.time_ns() // 1_000_000
            )
            return await self.profile_list(
                target, game, uid, group_rank, rank_limit, list(avatars), "米游社"
            )
        if re.fullmatch(REFRESH, cmd):
            uid = uid or self.required_uid(target, game)
            return await self.refresh_list(target, game, uid, group_rank, rank_limit)
        if cmd in {
            "面板",
            "面板列表",
            "加载面板",
            "重载面板",
            "重新加载面板",
            "角色面板",
            "角色面板列表",
            "面板角色",
            "面板角色列表",
        }:
            uid = uid or self.profile_uid(target, game, sender_card)
            # The SQLite roster is read on each list/reload. Only a cold list
            # enters profile_list's existing showcase fallback.
            return await self.profile_list(target, game, uid, group_rank, rank_limit)
        m = re.fullmatch(
            r"(.+?)(详细|详情|面板|面版|圣遗物|遗器|武器[1-7]?|伤害\d*|图鉴|资料|材料|养成材料|天赋|技能|行迹|命座|命之座|星魂)",
            cmd,
        )
        if not m:
            raise ValueError("无法识别角色指令")
        if m[2] in {"图鉴", "资料"}:
            enabled = wiki_enabled
        elif m[2] in {"命座", "命之座", "星魂", "天赋", "技能", "行迹"}:
            enabled = talent_enabled
        else:
            enabled = detail_enabled or m[2] in {"材料", "养成材料"}
        if not enabled:
            return None
        name = m[1].strip()
        detail_query = m[2] in {"详细", "详情", "面板", "面版"}
        refresh_character = detail_query and "更新" in name
        if detail_query or m[2].startswith(("遗器", "圣遗物", "武器", "伤害")):
            name = re.sub("老婆|老公", "", name)
        if refresh_character:
            name = name.replace("更新", "")
        character = await self.calc(
            "lookup",
            name=name.strip(),
            game=game,
            aliases=self.store.character_aliases(target.account),
        )
        if not character:
            if material_request:
                return await strategy.material(self.store, target, *material_request)
            return None
        game = character["game"]
        if refresh_character:
            uid = uid or self.required_uid(target, game)
            return await self.refresh_list(target, game, uid, group_rank, rank_limit)
        name = character["name"]
        if m[2] in {
            "图鉴",
            "资料",
            "材料",
            "养成材料",
            "天赋",
            "技能",
            "行迹",
            "命座",
            "命之座",
            "星魂",
        }:
            if not not_released_data and character["isRelease"] is False:
                return "未实装角色资料已禁用..."
            if material_request:
                guide = await strategy.material(self.store, target, *material_request)
                if guide is not None:
                    return guide
            mode = (
                "wiki"
                if m[2] in {"图鉴", "资料"}
                else (
                    "material"
                    if m[2] in {"材料", "养成材料"}
                    else "cons" if m[2] in {"命座", "命之座", "星魂"} else "talent"
                )
            )
            stats = (
                await abyss_stats.wiki_stats(self, name)
                if mode == "wiki" and game == "gs"
                else {}
            )
            return MiaoView(mode, {"id": character["id"], "game": game, **stats})
        uid = uid or self.profile_uid(target, game, sender_card)
        if character.get("isCustom"):
            return "自定义角色暂不支持此功能"
        if character.get("isRelease") is False and not character.get("isTraveler"):
            if int(uid) > 100000006:
                return "角色尚未实装"
            if not not_released_data:
                return "未实装角色面板已禁用..."
        char_id = str(character["id"])
        row = await self.ready_profile(game, uid, char_id)
        if row is None:
            await self.refresh_showcase(game, uid)
            row = await self.ready_profile(game, uid, char_id)
            if row is None:
                return (
                    f"⚠️ 暂无 {name} 数据，请：\n━━━━━━━━━━━━\n"
                    "📋 方式一：角色展柜更新（展柜需开启显示角色详情）\n"
                    "#更新面板    (原神)\n*更新面板    (星铁)\n\n"
                    "📋 方式二：全量更新（需先在私聊绑定 CK）\n"
                    "#米游社更新面板   (原神)\n*米游社更新面板   (星铁)"
                )
        enemy_level = self.store.enemy_level(target.owner) if game == "gs" else 80
        team_calc = self.team_calc()
        if group_rank:
            self.community.rankings.observe(target, game, uid, [character["id"]])
        mode = "profile"
        index = None
        if m[2] in {"圣遗物", "遗器"}:
            mode = "artis"
        elif m[2].startswith(("伤害", "武器")):
            mode = "dmg"
            if m[2][2:]:
                index = int(m[2][2:])
                await self.check_damage_index(
                    game, row, name, index, enemy_level, team_calc
                )
        return MiaoView(
            mode,
            {
                "uid": uid,
                "game": game,
                "avatar": row,
                "index": index,
                "enemyLv": enemy_level,
                "teamCalc": team_calc,
            },
        )

    def history(
        self,
        target: Target,
        game: str,
        cmd: str,
        miao_stat: bool = False,
        *,
        imported_uid: str = "",
        import_all: bool = False,
    ):
        if game not in {"gs", "sr"}:
            raise ValueError("当前记录格式支持原神和星铁")
        if re.fullmatch(FULL_HISTORY, cmd):
            if cmd.endswith(("关", "off")):
                self.full_history.pop(target.owner, None)
                return "已关闭全量更新抽卡记录"
            self.full_history[target.owner] = time.monotonic() + 600
            return (
                "已开启全量更新抽卡记录，在10分钟内您的首次抽卡记录将全量更新，用于修复在官方记录有效期内可能发生的数据错误"
            )
        if "帮助" in cmd:
            from .media import asset_bytes

            platform = cmd.removesuffix("帮助")
            if platform == "安卓":
                return "安卓抽卡记录获取教程：https://docs.qq.com/doc/DUWpYaXlvSklmVXlX"
            suffix = {
                "电脑": "-电脑",
                "pc": "-电脑",
                "ios": "-苹果",
                "苹果": "-苹果",
            }.get(platform, "")
            return asset_bytes(f"logHelp/记录帮助{suffix}.png", genshin=True)
        if ("导入" in cmd or "导出" in cmd) and target.group and "强制" not in cmd:
            action = "导入" if "导入" in cmd else "导出"
            prefix = "*" if game == "sr" else "#"
            return f"建议私聊{action}，若你确认要在此{action}，请发送【{prefix}强制{action}记录】"
        if "导入" in cmd:
            self.expect(target, "file", game, "all-games" if import_all else "")
            return "请发送Json文件"
        original_log = genshin_log_mode(cmd, miao_stat)
        original_count = uses_genshin_count(cmd, miao_stat)
        prefix = "*" if game == "sr" else "#"
        help_text = f"暂无抽卡记录\n{prefix}记录帮助，查看配置说明"
        if original_log or original_count or "导出" in cmd:
            owner = replace(target, data_user="").owner
            preferred = self.store.bindings(owner, game)
            uid = imported_uid or (preferred[0] if preferred else "")
            rows = self.store.records(owner, game, uid) if uid else []
            if not rows and not imported_uid:
                fallback = self.store.latest_character_log_uid(owner, game)
                if fallback and fallback != uid:
                    uid = fallback
                    rows = self.store.records(owner, game, uid)
            if not rows:
                return "当前绑定uid暂无抽卡记录" if original_count else help_text
        else:
            uid = imported_uid or self.required_uid(target, game)
            rows = self.store.records(target.owner, game, uid)
        if not rows:
            return "暂无抽卡记录"
        if "导出" in cmd:
            return export_wishes(game, uid, rows, cmd)
        rows = wish_item_details(game, rows)
        kind = cmd.removeprefix("喵喵").replace("up", "角色")
        all_pages = "全部" in kind and kind not in {"全部统计", "全部记录"}
        if all_pages:
            kind = kind.replace("全部", "")
        pools = (
            {"武器": 302, "常驻": 200, "集录": 500, "新手": 100}
            if game == "gs"
            else {
                "角色联动": 21,
                "武器联动": 22,
                "光锥联动": 22,
                "武器": 12,
                "光锥": 12,
                "常驻": 1,
                "新手": 2,
                "集录": 500,
            }
        )
        pool = next(
            (value for label, value in pools.items() if kind.startswith(label)),
            301 if game == "gs" else 11,
        )
        stat = kind.endswith("统计")
        if original_count:
            if re.sub(r"池|统计", "", kind) == "光锥":
                pool = 12
            data = calculate(
                "recordCount",
                uid=uid,
                game=game,
                pool=pool,
                poolName=POOL_LABELS[str(pool)],
                records=rows,
                isGroup=bool(target.group),
            )
            return (
                MiaoView("recordCount", {"game": game, "uid": uid, "data": data})
                if data
                else "该卡池暂无记录"
            )
        if original_log:
            original_pool = {
                "光锥": 12,
                "角色联动": 21,
                "武器联动": 22,
                "光锥联动": 22,
            }.get(re.sub(r"池|记录|祈愿|分析", "", kind), pool)
            data = calculate(
                "recordLog",
                uid=uid,
                game=game,
                pool=original_pool,
                poolName=POOL_LABELS[str(original_pool)],
                records=rows,
                allPools=original_log == "recordAllLog",
            )
            if data:
                return MiaoView(original_log, {"game": game, "uid": uid, "data": data})
            return (
                help_text if original_log == "recordAllLog" else "该卡池暂无记录"
            )
        if not stat and not any(
            int(record["uigf_gacha_type"]) == pool for record in rows
        ):
            return "该卡池暂无记录"
        if stat:
            category = {
                "角色": "char",
                "武器": "weapon",
                "光锥": "weapon",
                "常驻": "normal",
                "集录": "mix",
                "全部": "all",
            }
            pool_type = next(
                (value for label, value in category.items() if kind.startswith(label)),
                "up",
            )
        else:
            pool_type = pool
        return MiaoView(
            "gachaStat" if stat else "gachaDetail",
            {
                "uid": uid,
                "game": game,
                "player": self.store.player_header(game, uid),
                "records": rows,
                "pool": pool_type,
                "all": all_pages,
                "poolName": (
                    kind.removesuffix("统计") if stat else POOL_LABELS[str(pool)]
                ),
            },
        )
