"""MaiBot commands and scoped follow-ups for the standalone Yunzai plugin."""

from __future__ import annotations

import asyncio
import os
import subprocess
import base64
import importlib.util
import json
import re
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from maibot_sdk import Command, Field, HookHandler, MaiBotPlugin, PluginConfigBase
from maibot_sdk.types import HookMode, HookOrder

# MaiBot loads entry points by file location. Give this package its own namespace.
_PACKAGE = "maibot_yunzai_services"
if _PACKAGE not in sys.modules:
    directory = Path(__file__).resolve().parent / "yunzai"
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, directory / "__init__.py", submodule_search_locations=[str(directory)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)

from maibot_yunzai_services.admin import ACCOUNT_ADMIN, Admin, PATTERN as ADMIN_PATTERN
from maibot_yunzai_services.change_intent import quick_change_intent
from maibot_yunzai_services.legacy import group_schema, group_settings
from maibot_yunzai_services.prefixes import normalize_prefix
from maibot_yunzai_services import phrase_pilot
from maibot_yunzai_services.game import (
    ACCOUNT_PATTERN,
    Awaiting,
    COOKIE_BIND,
    COOKIE_HELP,
    COOKIE_NAME,
    COOKIE_QUERY,
    note_command,
    UID_ACTION,
    GAMES,
    BARE_PANEL,
    BARE_TALENT_LIST,
    HELP_PATTERN,
    HISTORY_PATTERN,
    POOL_LABELS,
    PROFILE_PATTERN,
    REFRESH,
    MYS_REFRESH,
    TALENT_REFRESH,
    TODAY_MATERIAL,
    COLLECTION,
    ROSTER_ALIAS,
    ROSTER_UID,
    STAT_ALIAS,
    THEATER_STAT_EXPLICIT,
    Card,
    Export,
    Game,
    split_game,
)
from maibot_yunzai_services.character_card import CharacterCards, ORIGINAL, resolve_for_account
from maibot_yunzai_services.rankings import (
    MANAGE_RANK, RANK, REFRESH_RANK, RESET_RANK, rank_query_kind, rank_query_name,
)
from maibot_yunzai_services.chat_tools import ChatTools
from maibot_yunzai_services.change_worker import ChangeWorker
from maibot_yunzai_services.hoyo import (
    MISSING_GAME_AUTHORIZATION,
    MISSING_GAME_UID,
    bind_game_roles,
    binding_replies,
)
from maibot_yunzai_services.community import COMMUNITY_PATTERN, MANUAL_PUSH, PUSH
from maibot_yunzai_services.calendar import calendar_command
from maibot_yunzai_services.simulation import PATTERN as SIMULATION_PATTERN, simulate
from maibot_yunzai_services.chronicle import (
    CODE_PATTERN, PATTERN as CHRONICLE_PATTERN, chronicle, ordinary_battle_command,
    public_role_command,
)
from maibot_yunzai_services.media import MiaoView, card, render_miao, render_news_pages
from maibot_yunzai_services.store import Store
from maibot_yunzai_services.showcase import ShowcaseError
from maibot_yunzai_services.status import Status, StatusReport, PATTERN as STATUS_PATTERN
from maibot_yunzai_services import (
    abyss_stats,
    aliases,
    battle_summary,
    birthday,
    diary,
    gacha_link,
    feature_names,
    news,
    payments,
    record_file_link,
    strategy,
    tarot,
    theater,
)
from maibot_yunzai_services.public_queries import (
    PATTERN as PUBLIC_QUERY_PATTERN,
    PublicQuotaError,
)
from maibot_yunzai_services.admin import miao_api_status
from maibot_yunzai_services.linked_accounts import (
    LinkedAccounts,
    PATTERN as LINKED_PATTERN,
)
from maibot_yunzai_services.transport import (
    AttachmentTooLarge,
    ForwardText,
    send_forward,
    Target,
    attachment,
    segments,
    send_export,
)


ADMIN_PATTERN += r"|^#" + STATUS_PATTERN + "$"

ACCOUNT_PATTERN += (
    r"|^#"
    + LINKED_PATTERN
    + "$|^#(?i:"
    + PUBLIC_QUERY_PATTERN
    + r"|c(?:oo)?k(?:ie)?代码)$"
)
ACCOUNT_PATTERN += r"|^#*(?i:配置公共查询c(?:oo)?k(?:ie)?)$"
ACCOUNT_PATTERN += "|" + diary.RAW_PATTERN
HISTORY_PATTERN += r"|^#?" + payments.PATTERN + "$"

COMMANDS = {
    "admin": ADMIN_PATTERN,
    "help": HELP_PATTERN,
    "account": ACCOUNT_PATTERN,
    "profile": PROFILE_PATTERN,
    "history": HISTORY_PATTERN,
    "community": COMMUNITY_PATTERN,
    "simulation": SIMULATION_PATTERN,
    "chronicle": CHRONICLE_PATTERN,
}


WIKI_QUERY = re.compile(r"(.+?)(天赋|技能|行迹|命座|命之座|星魂|资料|图鉴)")


def at_user(part: dict) -> str:
    data = part.get("data")
    if isinstance(data, dict):
        data = data.get("target_user_id") or data.get("qq") or data.get("user_id")
    return str(data or "")


PANEL_LIST = re.compile(
    r"(?P<name>(?:面板角色|角色面板|面板)(?:列表)?|(?:加载|重新加载|重载)面板|(?:圣遗物|遗器)列表)"
    r"(?:\s*(?P<uid>[1-9]\d{8,9}))?"
)


def group_query_text(target: Target, parts: list[dict]) -> tuple[str, str] | None:
    """Use only the current message text and independently addressed QQ mentions."""
    if not target.group or not target.account or target.user == target.account:
        return None
    text: list[str] = []
    mentioned_user = ""
    mentioned_bot = False
    quoted = False
    for part in parts:
        if part.get("type") == "at":
            user = at_user(part)
            if user == target.account:
                mentioned_bot = True
            elif re.fullmatch(r"[1-9][0-9]*", user):
                mentioned_user = user
        elif part.get("type") == "reply":
            quoted = True
        elif part.get("type") == "text":
            data = part.get("data")
            value = data.get("text") if isinstance(data, dict) else data
            if not isinstance(value, str):
                return None
            text.append(value)
        else:
            return None
    return ("".join(text).strip(), mentioned_user) if mentioned_user or mentioned_bot or quoted else None


class Settings(PluginConfigBase):
    config_version: Literal["0.1.0"] = "0.1.0"
    enabled: bool = True


class Config(PluginConfigBase):
    plugin: Settings = Field(default_factory=Settings)
    image_permission: int = Field(
        default=2, ge=0, le=2, description="角色图片维护权限，0 群员、1 管理员、2 主人"
    )
    alias_permission: int = Field(
        default=0, ge=0, le=2, description="角色别名维护权限，0 群员、1 管理员、2 主人"
    )
    group_rank: bool = Field(default=False, description="允许使用群排行")
    team_calc: bool = Field(default=False, description="使用喵喵固定组队增益计算伤害")
    miyoushe_device_id: str = Field(
        default="", description="米游社设备 ID 预留字段，当前版本仅保存配置值"
    )
    miyoushe_device_fp: str = Field(
        default="", description="米游社官方设备登记预留字段，当前版本仅保存配置值"
    )
    role_char_info_source: int = Field(default=4, ge=1, le=4, description="剧诗角色列表数据库")
    help_themes: list[str] = Field(
        default_factory=list, description="可选的本地帮助主题名，空列表随机选择可用主题"
    )
    help_theme_exclude: list[str] = Field(
        default_factory=lambda: ["default"], description="随机帮助主题排除列表"
    )
    help_columns: int = Field(default=3, ge=2, le=5, description="帮助菜单列数")
    help_column_width: int = Field(
        default=265, ge=100, le=500, description="帮助菜单单列宽度"
    )
    help_background_blur: bool = Field(default=True, description="帮助菜单背景毛玻璃")
    help_config_path: str = Field(default="", description="静态帮助 JS 字面量文件或 JSON 文件路径")
    generic_help: bool = Field(default=False, description="接管通用帮助，例如 /help")
    slash_to_hash: bool = Field(
        default=True, description="匹配云崽命令时将开头的斜杠视为井号"
    )
    owners: list[str] = Field(
        default_factory=list, description="允许管理插件的 QQ 用户 ID"
    )
    wish_recall: int = Field(
        default=110, ge=0, le=120, description="模拟十连普通结果撤回秒数"
    )
    separate_wish_limits: bool = Field(
        default=False, description="分别计算角色池和武器池的每日次数"
    )
    gacha_stat: bool = Field(
        default=False, description="由喵喵接管普通抽卡分析与统计命令"
    )
    avatar_list: bool = Field(
        default=False, description="喵喵接管角色、查询和 UID 快捷指令"
    )
    profile_stat: bool = Field(
        default=False, description="喵喵接管带筛选的练度汇总指令"
    )
    profile_server: str = Field(
        default="0",
        pattern=r"^[0-4]{1,3}$",
        description="原神公开面板服务，按国服、B服、外服填写，省略的位置沿用首位",
    )
    sr_profile_server: str = Field(
        default="0",
        pattern=r"^[0-4]{1,3}$",
        description="星铁公开面板服务，按国服、B服、外服填写，省略的位置沿用首位",
    )
    avatar_card: bool = Field(default=True, description="喵喵角色卡片与关系指令")
    costume_splash: bool = Field(default=True, description="使用彩蛋和自定义面板插图")
    pro_share_profile_img: bool = Field(default=False, description="加强角色共用面板图")
    abyss_summary: bool = False
    theater_summary: bool = False
    hard_summary: bool = False
    role_card: bool = Field(default=False, description="启用月谕圣牌及同群交换匹配")
    avatar_poke: bool = Field(default=True, description="戳机器人时展示角色卡")
    char_pic_se: bool = Field(
        default=False, description="启用服主安装的额外角色插画目录"
    )
    char_pic: bool = Field(default=True, description="启用独立角色写真查询")
    q_face: bool = Field(default=True, description="优先使用 Q 版角色头像")
    comma_group: int = Field(default=3, ge=1, le=999, description="数字逗号分组位数")
    not_released_data: bool = Field(default=False, description="允许查询未实装角色资料")
    original_pic: int = Field(default=3, ge=0, le=4, description="原版原图权限选项")
    auto_quit: int = Field(
        default=0, ge=0, le=2000, description="机器人刚进群时的自动退群人数上限，0 关闭"
    )
    welcome: bool = Field(default=False, description="发送入群欢迎")
    farewell: bool = Field(default=False, description="发送退群通知")
    keyword_replies: bool = Field(default=True, description="添加词条及关键词回复")
    add_limit: int = Field(
        default=0, ge=0, le=2, description="词条维护权限，0 群员、1 管理员、2 主人"
    )
    add_private: bool = Field(default=True, description="允许私聊维护最近群的词条")
    add_reply: bool = Field(default=True, description="词条回复引用触发消息")
    add_at: bool = Field(default=False, description="词条回复提及触发用户")
    add_recall: int = Field(
        default=60, ge=0, description="词条回复撤回秒数，0 表示保留"
    )
    group_rank_limit: int = Field(default=1, ge=1, le=5, description="群排行入榜资格")
    artis_number: int = Field(default=28, ge=4, le=100, description="圣遗物或遗器列表数量")
    rank_number: int = Field(default=15, ge=5, le=30, description="群排名显示的人数")
    daily_ten_pulls: int = Field(
        default=1, ge=1, le=100, description="每个会话每天允许的模拟十连次数"
    )
    help_pilot: bool = Field(
        default=False,
        description="仅在 groups 中指定的群接管喵喵帮助与版本，供新旧端切换验收",
    )
    panel_pilot_require_raw_text: bool = Field(
        default=False, description="面板试用只接管由 SnowLuma 确认为原始纯文本的消息"
    )
    private_binding_pilot_user: str = Field(
        default="", pattern=r"^(?:[1-9][0-9]*)?$",
        description="严格试用中可私聊绑定本人米游社账号的单个 QQ 号，留空关闭",
    )
    phrase_pilot_user: str = Field(
        default="", pattern=r"^(?:[1-9][0-9]*)?$",
        description="原群固定词条试用的单个主人 QQ，留空关闭",
    )
    private_enabled: bool = True
    disable_private: bool = Field(
        default=False, description="限制普通用户的云崽私聊命令，保留原版通行例外"
    )
    disable_private_message: str = Field(
        default="私聊功能已禁用，仅支持发送cookie，抽卡记录链接，记录日志文件",
        description="向触发私聊限制的用户发送的提示",
    )
    disable_private_allow: list[str] = Field(
        default_factory=lambda: ["stoken"], description="额外允许的私聊文字正则"
    )
    groups: list[str] = Field(
        default_factory=list, description="响应的 QQ 群；空列表表示所有已获准的群"
    )
    users: list[str] = Field(
        default_factory=list, description="响应的私聊用户；空列表表示所有已获准的用户"
    )
    peer_cache: str = Field(default="", description="QQ 客户端内的附件缓存目录")
    mounted_cache: str = Field(
        default="", description="同一缓存只读挂载到 MaiBot 后的路径"
    )


class YunzaiPlugin(MaiBotPlugin):
    config_model = Config

    @property
    def help_pilot_active(self) -> bool:
        return bool(
            self.config.help_pilot or os.getenv("YUNZAI_HELP_PILOT_GROUP")
            or os.getenv("YUNZAI_PANEL_PILOT_COMMAND")
            or os.getenv("YUNZAI_PANEL_PILOT_COMMANDS") is not None
        )

    async def on_load(self) -> None:
        started = time.monotonic()
        self.game = Game(Store(self.ctx.paths.data_dir / "game.sqlite3"))
        self.change_worker = ChangeWorker()
        self.game.change_parser = self.change_worker.parse
        group_schema(self.game.store)
        self.legacy_groups = {}
        self.command_cooldowns = {}
        self.private_notice_until = {}
        self.gacha_jobs = {}
        self.pay_jobs = {}
        self.archive_jobs = {}
        self.game.backfill_diary = self.queue_diary_backfill
        self.linked_accounts = LinkedAccounts(self.game.store)
        self.payments = payments.Payments(self.game.vault)
        self.admin = Admin(self.game.store)
        self.game.team_calc = lambda: self.option("team_calc")
        self.game.comma_group = lambda: self.option("comma_group")
        self.game.theater_source = lambda: self.option("role_char_info_source")
        self.game.not_released_data = lambda: self.option("not_released_data")
        self.game.profile_server = lambda game: self.option(
            "sr_profile_server" if game == "sr" else "profile_server"
        )
        self.status = Status(self.game.store)
        self.cards = CharacterCards(self.game.store)
        self.welcome_until = {}
        self.chat_tools = ChatTools(self.game.store)
        self.phrase_pilot_draft = None
        self.phrase_pilot_created = False
        self.phrase_pilot_row: tuple[str, str, int, str] | None = None
        self.community = self.game.community
        self.community.rankings.entry_limit = lambda: self.option("group_rank_limit")
        self.inboxes = {}
        self.inbox_tasks = {}
        self.file_timeouts: dict[tuple, asyncio.TimerHandle] = {}
        self.uid_timeouts: dict[tuple, asyncio.TimerHandle] = {}
        self.pending_card_originals = set()
        self.inbox_workers = asyncio.Semaphore(4)
        self.scheduler = asyncio.create_task(self._subscriptions())
        self.status.started = started
        self.status.load_time = time.monotonic() - started

    def enqueue(self, target: Target, operation: Callable[[], Awaitable[Any]]) -> None:
        """Preserve reply order within each QQ chat while other chats can progress."""
        key = (
            target.platform, target.account, target.scope,
            "group" if target.group else "private", target.group or target.user,
        )
        if key not in self.inboxes:
            self.inboxes[key] = deque()
        self.inboxes[key].append(operation)
        if key not in self.inbox_tasks:
            self.inbox_tasks[key] = asyncio.create_task(self._drain_inbox(key))

    async def _drain_inbox(self, key) -> None:
        queue = self.inboxes[key]
        try:
            while queue:
                operation = queue.popleft()
                try:
                    async with self.inbox_workers:
                        await operation()
                except Exception as error:
                    self.ctx.logger.warning("后台消息处理失败 %s", type(error).__name__)
        finally:
            self.inboxes.pop(key, None)
            self.inbox_tasks.pop(key, None)

    async def on_unload(self) -> None:
        for timers in (self.file_timeouts, self.uid_timeouts):
            for timer in timers.values():
                timer.cancel()
            timers.clear()
        workers = list(self.inbox_tasks.values())
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await self.change_worker.close()
        self.inboxes.clear()
        self.inbox_tasks.clear()
        self.pending_card_originals.clear()
        await self.chat_tools.close()
        jobs = [
            *self.gacha_jobs.values(),
            *self.pay_jobs.values(),
            *self.archive_jobs.values(),
        ]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self.scheduler.cancel()
        await asyncio.gather(self.scheduler, return_exceptions=True)
        self.game.pending.clear()

    async def sync_wishes(self, target: Target, link: gacha_link.WishLink) -> None:
        """Finish the private import without holding the adapter's receive hook open."""
        try:
            deadline = self.game.full_history.get(target.owner, 0)
            full = deadline > time.monotonic()
            progress = partial(self.deliver, target, "链接发送成功，数据获取中……")
            try:
                async with self.game.workers:
                    uid, result = await asyncio.wait_for(
                        gacha_link.sync_records(
                            self.game.store, target.owner, link, full, on_start=progress
                        ),
                        timeout=900,
                    )
            except Exception as error:
                result = (
                    self.safe_error(error)
                    if isinstance(error, ValueError)
                    else "抽卡记录更新失败，请稍后重试。"
                )
                await self.deliver(target, result)
                return
            consumed = full and uid and self.game.full_history.get(target.owner) == deadline
            if consumed:
                self.game.full_history.pop(target.owner, None)
            await self.deliver(target, result)
            if consumed:
                await self.deliver(target, "已关闭全量更新抽卡记录")
            if uid:
                view = await asyncio.to_thread(
                    self.game.history, target, link.game, "角色记录", imported_uid=uid
                )
                if isinstance(view, MiaoView):
                    await self.deliver(target, view)
        finally:
            self.gacha_jobs.pop(target.owner, None)

    async def leave_small_group(self, target: Target) -> bool:
        """Handle a confirmed self-join with a fresh and complete member list."""
        from maibot_yunzai_services.chat_tools import API

        members = await self.ctx.api.call(
            API + "group.get_group_member_list", group_id=target.group, no_cache=True
        )
        if (
            not isinstance(members, list)
            or not 0 < len(members) <= self.config.auto_quit
        ):
            return False
        if any(not isinstance(m, dict) or not m.get("user_id") for m in members):
            return False
        users = {str(m["user_id"]): m.get("role") for m in members}
        if users.get(target.account) not in {"member", "admin"} or set(
            self.config.owners
        ).intersection(users):
            return False
        await self.deliver(target, "禁止拉群，已自动退出")
        response = await self.ctx.api.call(
            API + "group.set_group_leave",
            params={"group_id": int(target.group), "is_dismiss": False},
        )
        if not isinstance(response, dict) or response.get("retcode") != 0:
            self.ctx.logger.warning("自动退出群组失败")
            return False
        return True

    def queue_diary_backfill(
        self,
        owner: str,
        account: str,
        game: str,
        uid: str,
        months: list[tuple[int, int]],
        now: datetime,
    ) -> None:
        key = account, game, uid
        if key in self.archive_jobs:
            return

        async def backfill() -> None:
            try:
                await diary.refresh(
                    self.game.vault, owner, account, game, uid, months, now
                )
            except Exception as error:
                self.ctx.logger.warning("札记后台补档失败 %s", type(error).__name__)
            finally:
                self.archive_jobs.pop(key, None)

        self.archive_jobs[key] = asyncio.create_task(backfill())

    async def archive_diaries(self, target: Target, game: str) -> None:
        try:
            done, total = await diary.archive(self.game.vault, target.account, game)
            label = "星琼" if game == "sr" else "原石"
            await self.deliver(
                target, f"{label}任务完成，已归档 {done}/{total} 个 UID。"
            )
        except Exception as error:
            self.ctx.logger.warning("札记任务失败 %s", type(error).__name__)
        finally:
            self.archive_jobs.pop((target.account, game), None)

    async def pay_report(self, target: Target, key: str, uid: str) -> None:
        try:
            async with self.game.workers:
                result = await asyncio.wait_for(
                    self.payments.refresh(target.owner, key, uid), 180
                )
        except ValueError as error:
            result = self.safe_error(error)
        except Exception:
            result = "充值查询失败，请稍后重试。"
        try:
            await self.deliver(target, result)
        except Exception as error:
            self.ctx.logger.warning("充值统计投递失败 %s", type(error).__name__)
        finally:
            self.pay_jobs.pop(target.owner, None)

    def start_pay_report(self, target: Target, key: str, uid: str = "") -> str:
        if target.owner in self.pay_jobs:
            return "正在获取消费数据，请稍候。"
        self.pay_jobs[target.owner] = asyncio.create_task(
            self.pay_report(target, key, uid)
        )
        return "正在获取消费数据，可能需要30秒。"

    async def _subscriptions(self) -> None:
        deadlines = {}
        while True:
            delay = 300
            if not self.help_pilot_active:
                try:
                    delay = await self.community.scheduled_tick(self, deadlines)
                except Exception as error:
                    self.ctx.logger.warning("订阅轮询失败 %s", type(error).__name__)
            await asyncio.sleep(delay)

    async def on_config_update(
        self, scope: str, config_data: dict, version: str
    ) -> None:
        """Use SDK-injected configuration on the next invocation."""

    def option(self, field: str):
        return self.admin.value(self.config, field)

    def group_options(self, target: Target, group: str = "") -> dict:
        if target.account not in self.legacy_groups:
            self.legacy_groups[target.account] = group_settings(
                self.game.store, target.account
            )
        scopes = self.legacy_groups[target.account]
        gid = group or target.group
        result = {}
        for scope in (
            "default",
            f"{target.account}:default",
            gid,
            f"{target.account}:{gid}",
        ):
            result.update(scopes.get(scope, {}))
        return result

    def enabled_for(self, target: Target, names: set[str]) -> bool:
        options = self.group_options(target)
        allow = set(options.get("enable") or [])
        deny = set(options.get("disable") or [])
        return not (deny & names) and (not allow or bool(allow & names))

    def addressed(
        self, target: Target, message: dict, parts: list, alias: bool
    ) -> bool:
        """Apply the original group's mention and bot nickname gate."""
        options = self.group_options(target)
        mode = options.get("onlyReplyAt", 0)
        if not target.group or not mode or not options.get("botAlias"):
            return True
        if alias or (mode == 2 and target.user in self.config.owners):
            return True
        for part in parts:
            if (
                target.account
                and part.get("type") == "at"
                and at_user(part) == target.account
            ):
                return True
        return bool(message.get("is_at") or message.get("is_mentioned"))

    def allowed(self, target: Target) -> bool:
        if not self.config.plugin.enabled or target.platform != "qq" or not target.user:
            return False
        if self.help_pilot_active:
            pinned = os.getenv("YUNZAI_HELP_PILOT_GROUP")
            return bool(
                target.group
                and target.group in self.config.groups
                and (not pinned or target.group == pinned)
            )
        if target.group:
            return not self.config.groups or target.group in self.config.groups
        return self.config.private_enabled and (
            not self.config.users or target.user in self.config.users
        )

    def private_limited(self, target: Target) -> bool:
        return (
            self.config.disable_private
            and not target.group
            and target.user != target.account
            and target.user not in self.config.owners
        )

    def private_text_allowed(self, text: str) -> bool:
        if re.search(
            r"ltoken|_MHYUUID|authkey=|导出记录(?:json)*|"
            r"(?:记录|安卓|苹果|ck|cookie|体力)帮助|^帮助$|"
            r"^#*(?:删除|我的)ck$|^#(?:我的)?(?:uid|UID)[0-9]{0,2}$",
            text,
        ):
            return True
        for pattern in self.config.disable_private_allow:
            if pattern:
                try:
                    if re.search(pattern, text):
                        return True
                except re.error:
                    continue
        return False

    def private_notice(self, target: Target, *, poke: bool = False) -> None:
        """Queue the prompt, throttling text and file prompts by bot and sender."""
        notice = self.config.disable_private_message
        if not notice:
            return
        if not poke:
            now = time.monotonic()
            key = target.account, target.user
            if self.private_notice_until.get(key, 0) > now:
                return
            self.private_notice_until = {
                k: expiry for k, expiry in self.private_notice_until.items() if expiry > now
            }
            self.private_notice_until[key] = now + 10
        self.enqueue(target, partial(self.deliver, target, notice))

    async def _send_news(self, target: Target, view: MiaoView) -> None:
        caption = view.values["caption"]
        try:
            async with self.game.workers:
                pages = await asyncio.to_thread(render_news_pages, view)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if view.values.get("push"):
                raise
            self.ctx.logger.warning("资讯图片生成失败 %s", type(error).__name__)
            post = view.values["data"].get("data", {})
            post_id = post.get("post", {}).get("post_id") if isinstance(post, dict) else None
            link = "https://www.miyoushe.com/" + news.SLUGS[view.values["game"]]
            if post_id:
                link += "/article/" + str(post_id)
            await self.deliver(target, caption + "\n" + link)
            return
        if len(pages) > 1 and view.values.get("estimateCover"):
            extra = await news.estimate_cover(self.game.store.path.parent, view.values["estimateCover"])
            if extra:
                pages.append(extra)
        parts = [{"type": "text", "data": {"text": caption}}]
        parts.extend({"type": "image", "data": {"file": "base64://" + base64.b64encode(page).decode()}}
                     for page in pages)
        if len(pages) == 1:
            await self.chat_tools.send_parts(self, target, parts)
            return
        nodes = [{"type": "node", "data": {"name": "麦麦", "uin": target.account, "content": parts}}]
        await send_forward(self.ctx, target, nodes, caption)
        self.status.record(target, "send", ["forward"])

    async def deliver(self, target: Target, result: Any, source_id: str = "") -> None:
        if target.data_user and not self.linked_accounts.is_current(target):
            return
        if hasattr(result, "__aiter__"):
            async for item in result:
                await self.deliver(target, item)
                if target.data_user and not self.linked_accounts.is_current(target):
                    return
            return
        if isinstance(result, MiaoView):
            render_options = {
                "renderScale": self.option("render_scale"),
                "qFace": self.option("q_face"),
                "commaGroup": self.option("comma_group"),
            }
            result.values.update(render_options)
            if result.mode in {"newsList", "newsArticle"} and result.values.get("caption"):
                await self._send_news(target, result)
                return
            if result.mode == "rank":
                from maibot_yunzai_services.rank_faces import prepare_rank_faces

                result.values["newsImages"] = await prepare_rank_faces(
                    self.game.store, target.account, result.values["members"]
                )
            if result.mode in {"roleCard", "roleExplore"}:
                from maibot_yunzai_services.news import pictures
                from maibot_yunzai_services.rank_faces import sender_face

                faces = {}
                if target.platform == "qq":
                    faces = await asyncio.to_thread(sender_face, self.game.store, target.user)
                if not faces and result.mode == "roleExplore":
                    index = result.values["data"]["index"]
                    icon = (index.get("role") or {}).get("game_head_icon")
                    if isinstance(icon, str) and icon:
                        faces = await pictures(self.game.store.path.parent / "game-icons", {icon})
                if faces:
                    result.values.setdefault("newsImages", {}).update(faces)
                    result.values["avatarUrl"] = next(iter(faces))
            if result.mode == "artisList":
                result.values["artisNumber"] = self.option("artis_number")
            if (
                result.mode in {"profile", "weapon", "dmg"}
                and "teamCalc" not in result.values
            ):
                result.values["teamCalc"] = self.game.team_calc()
        if isinstance(result, MiaoView) and result.mode in {
            "profile",
            "weapon",
            "dmg",
            "artis",
            "card",
        }:
            values = result.values
            if result.mode != "card":
                values["costumeSplash"] = self.option("costume_splash")
                values["proShareProfileImg"] = self.option("pro_share_profile_img")
            if result.mode == "card":
                asset = values["bg"]["img"]
                if asset.startswith("user-gallery/"):
                    values["galleryAsset"] = asset
                    values["galleryPayload"] = base64.b64encode(
                        self.cards.gallery.read(target.account, asset)
                    ).decode()
            elif values["costumeSplash"]:
                avatar = values.get("avatar") or {}
                gallery = self.cards.gallery
                values["panelGallerySources"] = gallery.panel_sources()
                values["panelGalleryHidden"] = await asyncio.to_thread(
                    gallery.hidden_panel_images, target.account
                )
                sampled = await asyncio.to_thread(
                    gallery.panel_sample,
                    target.account,
                    values["game"],
                    str(avatar.get("id", "")),
                )
                values["galleryFallback"] = False
                if not sampled and values["proShareProfileImg"]:
                    from maibot_yunzai_services.character_card import INDEX, resolve

                    game = values["game"]
                    name = INDEX.get(game, {}).get("chars", {}).get(
                        str(avatar.get("id", "")), {}
                    ).get("name", "")
                    base = resolve(name.removesuffix("Pro"), game) if name.endswith("Pro") else None
                    if base and base[0] == game:
                        sampled = await asyncio.to_thread(
                            gallery.panel_sample, target.account, game, base[1]
                        )
                        values["galleryFallback"] = bool(sampled)
                if sampled:
                    asset, count, data = sampled
                    values["galleryAsset"] = asset
                    values["galleryCount"] = count
                    values["galleryPayload"] = base64.b64encode(data).decode()
                else:
                    values.pop("galleryAsset", None)
                    values.pop("galleryCount", None)
        if isinstance(result, Export):
            await self.deliver(
                target, f"导出成功：{result.uid}.json，共{result.record_count}条 \n请接收文件"
            )
            try:
                await send_export(self.ctx, target, result.uid, result.data)
            except (ValueError, RuntimeError, OSError) as error:
                self.ctx.logger.warning("抽卡文件投递失败 %s", type(error).__name__)
                await self.deliver(target, "导出失败：QQ 客户端未能发送文件")
                return
            self.status.record(target, "send", ["file"])
            return
        if isinstance(result, ForwardText):
            nodes = [
                {
                    "type": "node",
                    "data": {
                        "name": "麦麦", "uin": target.account,
                        "content": [{"type": "text", "data": {"text": message}}],
                    },
                }
                for message in result.messages
            ]
            await send_forward(self.ctx, target, nodes, result.summary)
            self.status.record(target, "send", ["forward"])
            return
        if isinstance(result, MiaoView) and result.values.get("theater"):
            image = await asyncio.to_thread(render_miao, result)
            if target.data_user and not self.linked_accounts.is_current(target):
                return
            parts = [
                {"type": "text", "data": {"text": result.values["forwardText"]}},
                {
                    "type": "image",
                    "data": {"file": "base64://" + base64.b64encode(image).decode()},
                },
            ]
            nodes = [
                {
                    "type": "node",
                    "data": {"name": "麦麦", "uin": target.account, "content": [p]},
                }
                for p in parts
            ]
            await send_forward(self.ctx, target, nodes, "幻想真境剧诗入场角色")
            self.status.record(target, "send", ["forward"])
            return
        stream = await target.session(self.ctx)
        if target.data_user and not self.linked_accounts.is_current(target):
            return
        if (
            isinstance(result, MiaoView)
            and result.values.get("all")
            and result.mode in {"gachaDetail", "gachaStat"}
        ):
            pages = await self.game.calc(
                "gachaPages", mode=result.mode, **result.values
            )
            page_views = [
                MiaoView(
                    result.mode, {**render_options, "game": page["game"], "viewData": page}
                )
                for page in pages
            ]
            if len(page_views) > 1:
                nodes = []
                for view in page_views:
                    async with self.game.workers:
                        raw = await asyncio.to_thread(render_miao, view)
                    nodes.append(
                        {
                            "type": "node",
                            "data": {
                                "name": "麦麦",
                                "uin": target.account,
                                "content": [
                                    {
                                        "type": "image",
                                        "data": {
                                            "file": "base64://"
                                            + base64.b64encode(raw).decode()
                                        },
                                    }
                                ],
                            },
                        }
                    )
                unit = "期卡池" if result.mode == "gachaStat" else "条五星"
                page = pages[0]
                summary = f"UID:{page['uid']} {page['poolName']}，共{page['pageInfo']['count']}{unit}，分{len(nodes)}张图"
                await send_forward(self.ctx, target, nodes, summary)
                self.status.record(target, "send", ["forward"])
                return
            result = page_views[0]
        if isinstance(result, bytes):
            sent = await self.ctx.send.image(base64.b64encode(result).decode(), stream)
        elif isinstance(result, (Card, MiaoView)):
            async with self.game.workers:
                try:
                    if isinstance(result, MiaoView):
                        image = await asyncio.to_thread(render_miao, result)
                    else:
                        image = await asyncio.to_thread(
                            card, result.title, result.subtitle, result.rows
                        )
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    self.ctx.logger.warning("图片生成失败 %s", type(error).__name__)
                    if target.data_user and not self.linked_accounts.is_current(target):
                        return
                    fallback = (
                        result.values.get("versionFallback")
                        if isinstance(result, MiaoView) and result.mode == "version"
                        else None
                    )
                    await self.ctx.send.text(
                        fallback or "图片生成失败，请服主检查原版素材和 Chromium 配置",
                        stream,
                    )
                    return
            if target.data_user and not self.linked_accounts.is_current(target):
                return
            if isinstance(result, MiaoView) and result.mode == "simulation":
                data = result.values["data"]
                if data["nowFive"] == 0 and data["nowFour"] < 4:
                    delay = int(
                        self.group_options(target).get(
                            "delMsg", self.config.wish_recall
                        )
                    )
                    if delay > 0:
                        await self.chat_tools.send_parts(
                            self,
                            target,
                            [
                                {
                                    "type": "image",
                                    "data": {
                                        "file": "base64://"
                                        + base64.b64encode(image).decode()
                                    },
                                }
                            ],
                            delay,
                        )
                        return
            if isinstance(result, MiaoView) and (
                result.mode == "card" or result.values.get("originalArt")
            ):
                encoded = base64.b64encode(image).decode()
                mid = await self.chat_tools.send_parts(
                    self,
                    target,
                    [{"type": "image", "data": {"file": "base64://" + encoded}}],
                )
                self.cards.remember(
                    target,
                    [source_id, mid],
                    (
                        result.values["bg"]["img"]
                        if result.mode == "card"
                        else "panel:" + result.values["originalArt"]
                    ),
                )
                return
            sent = await self.ctx.send.image(base64.b64encode(image).decode(), stream)
        else:
            sent = await self.ctx.send.text(str(result), stream)
        if sent is False:
            raise RuntimeError("QQ 投递失败")
        self.status.record(
            target,
            "send",
            ["image" if isinstance(result, (bytes, Card, MiaoView)) else "text"],
        )

    def pilot_group_family(
        self, target: Target, kwargs: dict, *, addressed_to_bot: bool = False
    ) -> str | None:
        """Match a pilot command, optionally checking the legacy mention handoff."""
        command = kwargs.get("text")
        if (
            not target.account or target.account != os.getenv("YUNZAI_PANEL_PILOT_ACCOUNT")
            or not target.group or target.group != os.getenv("YUNZAI_HELP_PILOT_GROUP")
            or target.user == target.account
        ):
            return None
        from maibot_yunzai_services.panel_pilot import (
            group_query_families,
            pilot_command_family,
            pilot_whitelist,
        )

        message = kwargs.get("message") or {}
        info = message.get("message_info") or {}
        extra = info.get("additional_config") or {}
        marker = extra.get("snowluma_onebot_text_only")
        if addressed_to_bot:
            if not self.config.panel_pilot_require_raw_text or marker is not False:
                return None
        elif marker is False or (self.config.panel_pilot_require_raw_text and marker is not True):
            return None
        raw = message.get("raw_message")
        if raw is None:
            raw = message.get("message_segment")
        if isinstance(raw, dict):
            raw = raw.get("data") if raw.get("type") == "seglist" else [raw]
        if not isinstance(raw, list):
            return None
        text = []
        mentioned = False
        for part in raw:
            if not isinstance(part, dict):
                return None
            if addressed_to_bot and part.get("type") == "at" and at_user(part) == target.account:
                mentioned = True
                continue
            if part.get("type") != "text":
                return None
            data = part.get("data")
            value = data.get("text") if isinstance(data, dict) else data
            if not isinstance(value, str):
                return None
            text.append(value)
        raw_text = "".join(text)
        if addressed_to_bot:
            if not mentioned:
                return None
            command = raw_text.strip()
        elif not isinstance(command, str) or raw_text != command:
            return None
        configured = os.getenv("YUNZAI_PANEL_PILOT_COMMANDS")
        whitelist = (
            pilot_whitelist(configured)
            if configured is not None
            else pilot_whitelist(
                os.getenv("YUNZAI_PANEL_PILOT_COMMAND", ""), legacy=True
            )
        )
        if command not in whitelist:
            return None
        family = pilot_command_family(command)
        if not self.config.panel_pilot_require_raw_text and (
            family != "profile" or command in group_query_families()
        ):
            return None
        return family

    async def group_query(
        self, kwargs: dict, parts: list[dict], alias: str = ""
    ) -> tuple | None:
        target = Target.read(kwargs)
        parsed = group_query_text(target, parts)
        if not parsed or self.help_pilot_active:
            return None
        text, user = parsed
        if alias and text.startswith(alias):
            text = text[len(alias):].lstrip()
        text = normalize_prefix(text, slash_to_hash=self.config.slash_to_hash)
        game, cmd = split_game(text)
        if game != "zzz" and re.fullmatch(ROSTER_ALIAS, cmd) and text != cmd and self.option("avatar_list"):
            family = "profile"
        elif re.fullmatch(CHRONICLE_PATTERN, text) and (
            public_role_command(game, cmd)
            or (
                battle_summary.option(cmd) == "abyss_summary"
                and battle_summary.enabled(game, cmd, text, self.option("abyss_summary"))
            )
        ):
            family = "chronicle"
        elif game != "zzz" and (
            BARE_PANEL.fullmatch(cmd)
            or (re.fullmatch(PROFILE_PATTERN, text) and (PANEL_LIST.fullmatch(cmd) or "换" in cmd))
        ):
            family = "profile"
        elif user and self._matches_character_card(target, text, named_only=True):
            family = "character_card"
        else:
            return None
        now = time.monotonic()
        waiting = self.game.pending.get(target.conversation)
        draft = self.chat_tools.draft_for(target)
        if (waiting and waiting.expires > now) or (draft and draft.expires > now):
            return False, None, 0
        if family == "character_card":
            message = kwargs.get("message") or {}
            source_id = str(
                message.get("message_id")
                or (message.get("message_info") or {}).get("message_id")
                or ""
            )
            self._enqueue_character_card(target, game, cmd, source_id, user)
            return True, None, 2
        return await self.dispatch(
            family, {**kwargs, "text": text, "alias_mentioned": bool(alias), "group_query": True},
            mentioned_user=user,
        )

    def _matches_character_card(
        self, target: Target, command: str, *, named_only: bool = False
    ) -> bool:
        if not command.startswith(("#", "*")) or not self.option("avatar_card"):
            return False
        if not self.enabled_for(target, {"喵喵:角色查询", "角色卡片"}):
            return False
        if any(re.fullmatch(pattern, command) for pattern in COMMANDS.values()):
            return False
        game, cmd = split_game(command)
        return game in {"gs", "sr"} and self.cards.matches_card(
            target, game, cmd, named_only=named_only
        )

    def _enqueue_character_card(
        self, target: Target, game: str, cmd: str, source_id: str, mentioned_user: str = ""
    ) -> None:
        extra = self.option("char_pic_se")
        pending = target.account, self.cards.peer(target), source_id
        if source_id:
            self.pending_card_originals.add(pending)

        async def send_card() -> None:
            try:
                kwargs = {"mentioned_user": mentioned_user} if mentioned_user else {}
                card = await self.cards.display(self.game, target, game, cmd, extra, **kwargs)
                if card is not None:
                    await self.deliver(target, card, source_id)
            finally:
                self.pending_card_originals.discard(pending)

        self.enqueue(target, send_card)

    def _group_cooldown_available(
        self, target: Target, options: dict, *, claim: bool
    ) -> bool:
        now = time.monotonic()
        subjects = (
            (target.group, "groupCD"),
            ((target.group, target.user), "singleCD"),
        )
        cooldowns = self.command_cooldowns
        if any(cooldowns.get((target.account, subject), 0) > now for subject, _ in subjects):
            return False
        if claim:
            self.command_cooldowns = {
                key: end for key, end in cooldowns.items() if end > now
            }
            for subject, setting in subjects:
                if options.get(setting, 0) > 0:
                    self.command_cooldowns[target.account, subject] = (
                        now + options[setting] / 1000
                    )
        return True

    async def dispatch(
        self, family: str, kwargs: dict, *, mentioned_user: str = "", background: bool = False,
        pilot_handoff: bool = False,
    ) -> tuple:
        target = Target.read(kwargs)
        if not self.allowed(target):
            return False, None, 0
        if self.help_pilot_active and family != "help":
            if (family != "profile" and not pilot_handoff) or (
                self.pilot_group_family(target, kwargs) != family
            ):
                return False, None, 0
        command = str(kwargs.get("text", "")).strip()
        raw_command = command
        note = note_command(command) if family == "account" else None
        ledger = diary.query_command(command) if family == "account" else None
        calendar = calendar_command(command) if family == "community" else None
        if not self.help_pilot_active and not (note or ledger or calendar):
            normalized = normalize_prefix(command, slash_to_hash=self.config.slash_to_hash)
            if split_game(normalized) != split_game(command) and (
                re.fullmatch(COMMANDS[family], normalized)
                or (mentioned_user and family == "profile")
            ):
                now = time.monotonic()
                waiting = self.game.pending.get(target.conversation)
                draft = self.chat_tools.draft_for(target)
                if (waiting and waiting.expires > now) or (draft and draft.expires > now):
                    return False, None, 0
                command = normalized
                kwargs = {**kwargs, "text": normalized}
        game, cmd = note or ledger or calendar or split_game(command)
        if (
            family == "chronicle"
            and command.startswith("*原神")
            and re.fullmatch(CODE_PATTERN, cmd)
        ):
            game = "sr"
        diary_query = family == "account" and game in {"gs", "sr"} and bool(re.fullmatch(diary.PATTERN, cmd))
        strategy_query = family == "community" and re.fullmatch(r"#?" + strategy.PATTERN, command)
        news_query = family == "community" and re.fullmatch(news.PATTERN, command)
        material = family == "profile" and strategy.material_role(self.game.store, target, game, cmd)
        if material:
            background = True
        if strategy_query:
            game, cmd = "gs", command.removeprefix("#")
            if not strategy.accepts(self.game.store, target, cmd):
                return False, None, 0
            background = True
        if note or diary_query or strategy_query or news_query or material:
            message = kwargs.get("message") or {}
            draft = self.chat_tools.draft_for(target)
            if (
                message.get("is_notify")
                or target.user == target.account
                or (draft and draft.expires > time.monotonic())
            ):
                return False, None, 0
            raw = message.get("raw_message") or message.get("message_segment")
            for part in segments(raw):
                if part.get("type") in {"text", "image", "reply"}:
                    continue
                if (
                    part.get("type") == "at"
                    and target.account
                    and at_user(part) == target.account
                ):
                    continue
                return False, None, 0
        explicit_uid = ""
        if family == "profile" and not mentioned_user:
            if wiki := self.wiki_command(target, command):
                game, cmd = wiki
                background = True
            elif WIKI_QUERY.fullmatch(cmd) and not BARE_TALENT_LIST.fullmatch(cmd):
                if not re.fullmatch(TALENT_REFRESH, cmd) and not TODAY_MATERIAL.fullmatch(cmd):
                    return False, None, 0
        change_query = family == "profile" and "换" in cmd and not cmd.endswith("帮助")
        panel_list = PANEL_LIST.fullmatch(cmd) if family == "profile" else None
        roster = family == "profile" and re.fullmatch(ROSTER_ALIAS, cmd) and self.option("avatar_list")
        if family == "profile" and kwargs.get("group_query") and not (change_query or panel_list or roster):
            panel = BARE_PANEL.fullmatch(cmd)
            if (
                self.help_pilot_active
                or family != "profile"
                or game == "zzz"
                or not panel
                or panel["change"]
                or "更新" in panel["name"]
                or not self.option("avatar_profile")
            ):
                return False, None, 0
            name = re.sub(r"老婆|老公", "", panel["name"]).strip()
            character = resolve_for_account(self.game.store, target.account, name, game)
            if character is None:
                return False, None, 0
            game = character[0]
            cmd = name + panel["mode"]
            explicit_uid = panel["uid"] or ""
            if explicit_uid and not mentioned_user:
                cmd += " " + explicit_uid
        elif panel_list:
            explicit_uid = panel_list["uid"] or ""
            if game != "zzz" and panel_list["name"] == "遗器列表":
                game = "sr"
            if mentioned_user:
                cmd = panel_list["name"]
        collection_cmd = re.sub(r"\s*[1-9]\d{7,9}$", "", cmd).strip()
        if family in {"profile", "chronicle"} and cmd == "角色":
            prefixed = str(kwargs.get("text", "")).strip() != "角色"
            family = (
                "profile" if prefixed and self.option("avatar_list") else "chronicle"
            )
        if family == "profile":
            if cmd in {"角色统计", "武器统计"}:
                family = "history"
            elif re.fullmatch(theater.PATTERN, collection_cmd) and (
                game != "gs"
                or not command.startswith("#202")
                or (
                    not re.fullmatch(THEATER_STAT_EXPLICIT, cmd)
                    and not self.option("profile_stat")
                )
            ):
                return False, None, 0
            elif (
                re.fullmatch(ROSTER_UID, cmd)
                or re.fullmatch(ROSTER_ALIAS, collection_cmd)
            ) and not self.option("avatar_list"):
                return False, None, 0
            elif (
                re.fullmatch(STAT_ALIAS, collection_cmd)
                and collection_cmd != "练度统计"
                and not self.option("profile_stat")
            ):
                return False, None, 0
        if not mentioned_user:
            target = self.linked_accounts.for_query(target, family, cmd)
        options = self.group_options(target)
        summary = family == "chronicle" and battle_summary.enabled(
            game, cmd, raw_command, self.option(battle_summary.option(cmd))
        )
        if family == "chronicle" and re.fullmatch(battle_summary.PATTERN, cmd):
            if not summary and not ordinary_battle_command(game, cmd):
                return False, None, 0
            kwargs = {**kwargs, "summary_raw": raw_command}
        features = feature_names.names(
            family,
            cmd,
            summary,
            self.option("gacha_stat") if family == "history" else False,
        )
        revoke_public = family == "account" and not target.group and cmd.lower() == "取消共享查询ck"
        if not revoke_public and not self.enabled_for(target, features):
            return False, None, 0
        if self.private_limited(target) and not self.private_text_allowed(
            str(kwargs.get("text", "")).strip()
        ) and not revoke_public:
            self.private_notice(target)
            return True, None, 2
        if target.group:
            msg = kwargs.get("message") or {}
            parts = list(segments(msg.get("raw_message") or msg.get("message_segment")))
            if not self.addressed(
                target, msg, parts, bool(kwargs.get("alias_mentioned"))
            ):
                return False, None, 0
            if not self._group_cooldown_available(target, options, claim=not change_query):
                return False, None, 0
        if family == "chronicle" and re.fullmatch(tarot.PATTERN, cmd):
            if cmd.endswith(tarot.TRADE) and not target.group:
                await self.deliver(target, "「月谕圣牌交换」仅支持在群聊中查询。")
                return True, None, 2
            if not self.option("role_card") and (
                not cmd.startswith("喵喵") or cmd.endswith(tarot.TRADE)
            ):
                return False, None, 0
        if family == "help" and not cmd.startswith("喵喵") and not self.option("generic_help"):
            return False, None, 0
        if change_query:
            if self.option("profile_change") and not self.option("avatar_profile"):
                return False, None, 0
            spec = None
            try:
                change_aliases = self.game.store.character_aliases(target.account)
                quick_match = quick_change_intent(game, cmd, change_aliases)
                if not quick_match:
                    spec = await self.game.parse_profile_change(
                        game, cmd, aliases=change_aliases
                    )
            except Exception as error:
                self.ctx.logger.warning("面板替换识别失败 %s", type(error).__name__)
                return False, None, 0
            if quick_match:
                kwargs = {**kwargs, "change_aliases": change_aliases}
            elif spec:
                kwargs = {**kwargs, "change_spec": spec}
            else:
                return False, None, 0
            if target.group and not self._group_cooldown_available(
                target, options, claim=True
            ):
                return False, None, 0
            background = True
        if family == "account" and (
            note or diary_query or UID_ACTION.fullmatch(cmd) or COOKIE_HELP.fullmatch(cmd)
            or COOKIE_QUERY.fullmatch(cmd) or re.fullmatch("删除" + COOKIE_NAME, cmd, re.I)
        ):
            background = True
        if family == "chronicle" and (
            "兑换码" in features
            or summary
            or public_role_command(game, cmd, summary)
            or (game == "gs" and re.fullmatch(abyss_stats.PATTERN, cmd))
            or (
                game == "gs"
                and battle_summary.option(cmd) == "theater_summary"
                and re.fullmatch(battle_summary.PATTERN, cmd)
            )
        ):
            background = True
        if family == "community" and (
            re.fullmatch(aliases.MIAO_PATTERN, cmd)
            or news_query
            or (command.startswith("#") and re.fullmatch(MANUAL_PUSH, cmd))
            or (game == "gs" and cmd.startswith(("养成计算", "培养计算")))
            or cmd in {"日历", "日历列表"}
        ):
            background = True
        if family == "simulation":
            background = True
        if family == "admin" and re.fullmatch(ACCOUNT_ADMIN, cmd):
            background = True
        if family == "admin" and cmd == "版本":
            background = True
        if family == "community" and re.fullmatch(RANK, cmd):
            if any(re.fullmatch(pattern, cmd) for pattern in (REFRESH_RANK, MANAGE_RANK, RESET_RANK)):
                if not target.group:
                    return True, None, 2
            else:
                kind = rank_query_kind(cmd)
                if not kind or (not target.group and kind != "super"):
                    return False, None, 0
                name = rank_query_name(cmd)
                if name:
                    if resolve_for_account(self.game.store, target.account, name, game) is None:
                        return False, None, 0
                elif kind != "list":
                    return False, None, 0
            background = True
        if family == "history" and game in {"gs", "sr"} and re.fullmatch(
            r"(?:强制)?(?:导入|导出)记录(?:json)?(?:v[234])?", cmd
        ):
            group_prompt = target.group and "强制" not in cmd
            if group_prompt or "导入" in cmd:
                # Open the listener before the hook returns so a fast upload cannot be missed.
                prompt = self.game.history(
                    target, game, cmd, import_all=bool(
                        re.fullmatch(r"#?(?:强制)?导入记录(?:json)?(?:v[234])?", command)
                    ),
                )
                if not group_prompt:
                    message = kwargs.get("message") or {}
                    source_id = message.get("message_id") or (message.get("message_info") or {}).get("message_id")
                    self._schedule_file_timeout(target, source_id)
                send = self._mention_sender if group_prompt else self.deliver
                self.enqueue(target, partial(send, target, prompt))
                return True, None, 2
            background = True
        if panel_list or (roster and kwargs.get("group_query")):
            background = True
        if family == "admin" and re.fullmatch(STATUS_PATTERN, cmd):
            background = True
        if family == "profile" and re.fullmatch(theater.PATTERN, cmd):
            background = True
        if (
            family == "history"
            and cmd.endswith(("记录", "统计", "祈愿", "分析", "帮助"))
            and not re.search("导入|导出", cmd)
        ):
            background = True
        if family == "profile" and any(
            re.fullmatch(pattern, collection_cmd)
            for pattern in (REFRESH, MYS_REFRESH, TALENT_REFRESH, COLLECTION)
        ):
            background = True
        if family == "profile" and self.option("avatar_profile") and game != "zzz":
            panel = BARE_PANEL.fullmatch(cmd)
            if panel and not panel["change"]:
                name = re.sub(r"老婆|老公", "", panel["name"]).strip()
                if panel["mode"] in {"详细", "详情", "面板", "面版"}:
                    name = name.replace("更新", "").strip()
                background = background or resolve_for_account(self.game.store, target.account, name, game) is not None
        operation = partial(
            self._run_command, family, target, kwargs, game, cmd, mentioned_user,
            explicit_uid, summary, options, pilot_handoff=pilot_handoff,
        )
        if background:
            self.enqueue(target, operation)
            return True, None, 2
        return await operation()

    async def _run_command(
        self, family, target, kwargs, game, cmd, mentioned_user, explicit_uid,
        summary, options, *, pilot_handoff: bool = False,
    ) -> tuple:
        if target.data_user and not self.linked_accounts.is_current(target):
            target = replace(target, data_user="")
        try:
            if family == "admin" and re.fullmatch(STATUS_PATTERN, cmd):
                result = await asyncio.to_thread(
                    self.status.report,
                    target, cmd, target.user in self.config.owners
                )
                if isinstance(result, StatusReport) and result.notice:
                    await self.deliver(target, result.notice)
            elif family == "admin" and re.fullmatch(ACCOUNT_ADMIN, cmd):
                if target.user not in self.config.owners:
                    result = "只有主人可以使用此命令"
                elif cmd == "用户统计":
                    data = self.game.vault.statistics(target.account)
                    data["publicPool"] = self.game.public_queries.statistics(target.account)
                    result = MiaoView(
                        "accountStats",
                        {"game": "gs", "data": data},
                    )
                elif cmd.startswith("删除"):
                    count = self.game.vault.delete_invalid(target.account)
                    self.game.vault.clear_stale_account_state(target.account)
                    result = f"已删除{count}个无效绑定" if count else "暂无无效用户..."
                else:
                    reset = cmd.startswith("重置")
                    self.game.public_queries.prune(target.account, reset=reset)
                    self.game.vault.clear_stale_account_state(target.account)
                    rows = self.game.vault.admin_rows(target.account)
                    checked = 0
                    for owner, game_id, uid, *_ in rows:
                        try:
                            await self.game.vault.check(owner, game_id, uid)
                            checked += 1
                        except Exception:
                            pass
                    verified, total = await self.game.public_queries.refresh(target.account)
                    action = "重置" if reset else "刷新"
                    result = (
                        f"用户缓存已{action}...\n通过【#用户统计】命令可查看详情\n"
                        f"已核验 {checked}/{len(rows)} 个本人绑定、{verified}/{total} 个专用公共授权。"
                    )
            elif family == "admin" and cmd == "喵喵api":
                if target.user not in self.config.owners:
                    result = "只有主人可以使用此命令"
                elif target.group:
                    result = "请在私聊中查询喵喵 API 状态"
                else:
                    result = await asyncio.to_thread(miao_api_status)
            elif family == "admin":
                result = self.admin.command(
                    self.config, cmd, target.user in self.config.owners
                )
            elif family == "help":
                result = (
                    MiaoView("version", {})
                    if cmd.endswith("版本")
                    else MiaoView(
                        "help",
                        {
                            "owner": target.user in self.config.owners,
                            "theme": self.config.help_themes,
                            "themeExclude": self.config.help_theme_exclude,
                            "colCount": self.config.help_columns,
                            "colWidth": self.config.help_column_width,
                            "bgBlur": self.config.help_background_blur,
                            "helpConfigPath": self.config.help_config_path,
                            "helpOverrides": [
                                key
                                for field, key in (
                                    ("help_themes", "theme"),
                                    ("help_theme_exclude", "themeExclude"),
                                    ("help_columns", "colCount"),
                                    ("help_column_width", "colWidth"),
                                    ("help_background_blur", "bgBlur"),
                                )
                                if field in self.config.model_fields_set
                            ],
                        },
                    )
                )
            elif family == "account":
                if re.fullmatch(LINKED_PATTERN, cmd):
                    result = self.linked_accounts.command(target, cmd)
                elif re.fullmatch(PUBLIC_QUERY_PATTERN, cmd, re.I):
                    if target.group:
                        result = "请在机器人私聊中管理公共查询授权"
                    elif (
                        cmd.startswith(("配置", "删除", "使用"))
                        and target.user not in self.config.owners
                    ):
                        result = "只有主人可以使用此命令"
                    elif cmd.startswith("配置"):
                        self.game.expect(target, "cookie-public", "gs")
                        result = "请发送米游社cookie......\n配置后该ck将会加入公共查询池。请使用专用的国服原神授权。"
                    else:
                        result = self.game.public_queries.settings(target, cmd)
                elif cmd in {"原石任务", "星琼任务"}:
                    game = "sr" if "星琼" in cmd else "gs"
                    if target.user not in self.config.owners:
                        result = "只有主人可以使用此命令"
                    elif (target.account, game) in self.archive_jobs:
                        result = "任务正在执行，完成前请勿重复执行"
                    else:
                        self.archive_jobs[target.account, game] = asyncio.create_task(
                            self.archive_diaries(target, game)
                        )
                        result = f"开始任务：保存{cmd[:2]}数据，完成前请勿重复执行"
                else:
                    result = await self.game.account(target, game, cmd)
            elif family == "profile":
                message = kwargs.get("message") or {}
                sender = (message.get("message_info") or message).get("user_info") or {}
                card = (sender.get("user_cardname") or sender.get("user_nickname") or "") if target.group else ""
                query_context = {}
                if "换" in cmd and not cmd.endswith("帮助"):
                    query_context = {
                        "mentioned_user": mentioned_user,
                        "sender_card": card,
                        "change_spec": kwargs.get("change_spec"),
                        "change_aliases": kwargs.get("change_aliases"),
                    }
                elif mentioned_user:
                    uid = explicit_uid
                    if not uid:
                        owner = replace(target, data_user=mentioned_user).owner
                        bindings = self.game.store.bindings(owner, game)
                        if not bindings:
                            raise ValueError("对方尚未绑定该游戏的UID")
                        uid = bindings[0]
                    cmd = f"{cmd} {uid}"
                elif card:
                    query_context = {"sender_card": card}
                result = await self.game.profile(
                    target,
                    game,
                    cmd,
                    target.user in self.config.owners,
                    self.option("group_rank"),
                    self.option("rank_number"),
                    detail_enabled=self.option("avatar_profile"),
                    change_enabled=self.option("profile_change"),
                    wiki_enabled=self.option("char_wiki"),
                    talent_enabled=self.option("char_talent"),
                    not_released_data=self.option("not_released_data"),
                    **query_context,
                )
            elif (
                family == "community"
                and str(kwargs.get("text", "")).strip().startswith("#")
                and re.fullmatch(MANUAL_PUSH, cmd)
            ):
                if target.user not in self.config.owners:
                    result = "只有主人可以使用此命令"
                else:
                    await self.community.tick(self, manual_account=target.account)
                    return True, None, 2
            elif family == "community":
                moderator = False
                growth = (
                    {"growth_notice": partial(self.deliver, target)}
                    if game == "gs" and cmd.startswith(("养成计算", "培养计算"))
                    else {}
                )
                if (
                    target.group
                    and target.user not in self.config.owners
                    and (
                        (
                            self.config.alias_permission == 1
                            and re.fullmatch(aliases.PATTERN, cmd)
                            and cmd.startswith(("设置", "配置", "删除"))
                        )
                        or re.fullmatch(PUSH, cmd)
                        or re.fullmatch(REFRESH_RANK, cmd)
                        or re.fullmatch(MANAGE_RANK, cmd)
                    )
                ):
                    from maibot_yunzai_services.chat_tools import API

                    member = await self.ctx.api.call(
                        API + "group.get_group_member_info",
                        group_id=target.group,
                        user_id=target.user,
                        no_cache=True,
                    )
                    moderator = (member or {}).get("role") in {"owner", "admin"}
                group_members = None
                if (
                    target.group and re.fullmatch(REFRESH_RANK, cmd)
                    and (moderator or target.user in self.config.owners)
                ):
                    from maibot_yunzai_services.chat_tools import API

                    await self.deliver(target, "面板数据刷新中，等待时间可能较长，请耐心等待...")
                    try:
                        members = await self.ctx.api.call(
                            API + "group.get_group_member_list", group_id=target.group, no_cache=True,
                        )
                    except Exception as error:
                        self.ctx.logger.warning("群排行成员读取失败 %s", type(error).__name__)
                        members = None
                    if isinstance(members, list) and all(
                        isinstance(m, dict) and re.fullmatch(r"[1-9][0-9]*", str(m.get("user_id")))
                        and str(m.get("group_id", target.group)) == target.group
                        for m in members
                    ):
                        group_members = {str(m["user_id"]) for m in members}
                result = await self.community.command(
                    target,
                    game,
                    cmd,
                    target.user in self.config.owners,
                    await target.session(self.ctx),
                    moderator,
                    self.option("rank_number"),
                    self.config.alias_permission,
                    group_rank=self.option("group_rank"),
                    group_members=group_members,
                    **growth,
                )
            elif family == "simulation":
                msg = kwargs.get("message") or {}
                user = (msg.get("message_info") or msg).get("user_info") or {}
                result = simulate(
                    self.game.store,
                    target,
                    cmd,
                    target.user in self.config.owners,
                    int(options.get("count", self.config.daily_ten_pulls)),
                    user.get("user_cardname")
                    or user.get("user_nickname")
                    or target.user,
                    bool(
                        options.get("LimitSeparate", self.config.separate_wish_limits)
                    ),
                    quota_name=user.get("user_cardname") or "",
                )
                if isinstance(result, str):
                    parts = [{"type": "text", "data": {"text": result}}]
                    path_reply = cmd.startswith("定轨")
                    if path_reply and target.group:
                        parts.insert(0, {"type": "at", "data": {"qq": target.user}})
                    delay = (
                        0
                        if path_reply
                        else int(options.get("delMsg", self.config.wish_recall))
                    )
                    await self.chat_tools.send_parts(self, target, parts, delay)
                    return True, None, 2
            elif family == "chronicle":
                message = kwargs.get("message") or {}
                user = (message.get("message_info") or message).get("user_info") or {}
                sender = user.get("user_cardname") or user.get("user_nickname") or ""
                result = await chronicle(
                    self.game,
                    target,
                    game,
                    cmd,
                    sender,
                    summary,
                    mentioned_user=mentioned_user,
                    sender_card=sender if target.group and not pilot_handoff else "",
                    summary_raw=kwargs.get("summary_raw"),
                    summary_fallback=not summary or self.enabled_for(target, {"角色查询"}),
                )
            else:
                if re.fullmatch(payments.PATTERN, cmd):
                    uid = self.payments.current(target.owner)
                    result = payments.GUIDE
                    if not cmd.endswith("帮助"):
                        report = self.payments.cached(target.owner, uid)
                        if report and not cmd.startswith("更新"):
                            result = report
                        elif key := self.payments.refresh_key(target.owner, uid):
                            result = self.start_pay_report(target, key, uid)
                else:
                    result = await asyncio.to_thread(
                        self.game.history,
                        target,
                        game,
                        cmd,
                        self.option("gacha_stat"),
                    )
            if result is None:
                return False, None, 0
        except ValueError as error:
            # Provider and parser exceptions may contain request data. Only show
            # local validation errors whose first argument is a short Chinese hint.
            result = self.safe_error(error)
        except Exception as error:
            self.ctx.logger.warning("指令失败 %s/%s", family, type(error).__name__)
            result = "请求失败，请检查账号授权、服务连通性和插件依赖"
        if (
            pilot_handoff
            and self.config.panel_pilot_require_raw_text
            and not self.config.private_enabled
            and (family, cmd) in {("account", "体力"), ("chronicle", "角色卡片")}
        ):
            hints = {
                MISSING_GAME_UID: "当前试用账号尚未绑定原神 UID，本次无法查询。",
                MISSING_GAME_AUTHORIZATION: "当前试用账号暂无可用的原神查询授权，本次无法查询。",
            }
            if isinstance(result, str):
                result = hints.get(result, result)
            elif hasattr(result, "__aiter__"):
                result = (
                    hints.get(item, item) if isinstance(item, str) else item
                    async for item in result
                )
        info = kwargs.get("message") or {}
        source_id = str(
            info.get("message_id") or (info.get("message_info") or {}).get("message_id") or ""
        )
        if family == "account" and cmd.lower() == "绑定uid":
            waiting = self.game.pending.get(target.conversation)
            if waiting and waiting.kind == "uid":
                self._schedule_input_timeout(target, source_id, self.uid_timeouts)
            if target.group:
                self.enqueue(target, partial(self._mention_sender, target, result))
            else:
                self.enqueue(target, partial(self.deliver, target, result, source_id))
        elif family == "account" and COOKIE_BIND.fullmatch(cmd):
            self.enqueue(target, partial(self.deliver, target, result, source_id))
        else:
            await self.deliver(target, result, source_id)
        return True, None, 2

    @staticmethod
    def safe_error(error: ValueError) -> str:
        if type(error) in {ShowcaseError, AttachmentTooLarge, PublicQuotaError}:
            return str(error)
        text = str(error)
        if (
            type(error) is ValueError
            and re.fullmatch(r"[\u3000-\u9fff A-Za-z0-9#，。、；：·/.%-]{1,100}", text)
            and re.search(r"[\u4e00-\u9fff]", text)
        ):
            return text
        return "文件或参数格式异常，请核对后重试"

    @Command(
        "yunzai_admin",
        description="喵喵设置、版本和维护入口",
        pattern=ADMIN_PATTERN,
        timeout_ms=45000,
    )
    async def admin_command(self, **kwargs):
        return await self.dispatch("admin", kwargs)

    @Command(
        "yunzai_help",
        description="喵喵命令与版本",
        pattern=r"^(?:/|#)?喵喵(?:命令|帮助|菜单|help|说明|功能|指令|使用说明|版本)$",
    )
    async def help_command(self, **kwargs):
        return await self.dispatch("help", kwargs, background=True)

    @Command(
        "yunzai_accounts",
        description="UID、便笺与签到",
        pattern=ACCOUNT_PATTERN,
        timeout_ms=45000,
    )
    async def account_command(self, **kwargs):
        return await self.dispatch("account", kwargs)

    @Command(
        "yunzai_profile",
        description="角色图鉴、面板与伤害",
        pattern=PROFILE_PATTERN,
        timeout_ms=60000,
    )
    async def profile_command(self, **kwargs):
        if self.help_pilot_active and self.config.panel_pilot_require_raw_text:
            return False, None, 0
        if not self.help_pilot_active:
            message = kwargs.get("message") or {}
            parts = list(
                segments(message.get("raw_message") or message.get("message_segment"))
            )
            if result := await self.group_query(kwargs, parts):
                return result
        return await self.dispatch("profile", kwargs)

    @Command(
        "yunzai_history",
        description="抽卡历史、分析与导入导出",
        pattern=HISTORY_PATTERN,
        timeout_ms=180000,
    )
    async def history_command(self, **kwargs):
        return await self.dispatch("history", kwargs)

    @Command(
        "yunzai_community",
        description="养成、排行、别名、卡池、资讯与订阅",
        pattern=COMMUNITY_PATTERN,
        timeout_ms=60000,
    )
    async def community_command(self, **kwargs):
        return await self.dispatch("community", kwargs)

    @Command(
        "yunzai_simulation",
        description="模拟十连与武器定轨",
        pattern=SIMULATION_PATTERN,
        timeout_ms=45000,
    )
    async def simulation_command(self, **kwargs):
        return await self.dispatch("simulation", kwargs)

    @Command(
        "yunzai_chronicle",
        description="游戏战绩、探索与角色档案",
        pattern=CHRONICLE_PATTERN,
        timeout_ms=60000,
    )
    async def chronicle_command(self, **kwargs):
        message = kwargs.get("message") or {}
        parts = list(segments(message.get("raw_message") or message.get("message_segment")))
        if result := await self.group_query(kwargs, parts):
            return result
        return await self.dispatch("chronicle", kwargs)

    @HookHandler(
        "chat.receive.before_process",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=45000,
    )
    async def generic_help_hook(self, **kwargs):
        """Handle opted-in generic help after the host's early chat filters."""
        if not self.option("generic_help"):
            return {"action": "continue"}
        target = Target.read(kwargs)
        msg = kwargs.get("message") or {}
        if (
            not self.allowed(target)
            or msg.get("is_notify")
            or target.user == target.account
            or target.conversation in self.game.pending
        ):
            return {"action": "continue"}
        parts = segments(msg.get("raw_message") or msg.get("message_segment"))
        text = "".join(
            str(p["data"].get("text", "") if isinstance(p["data"], dict) else p["data"])
            for p in parts
            if p.get("type") == "text"
        ).strip()
        if "喵喵" not in text and re.fullmatch(HELP_PATTERN, text):
            handled, _, _ = await self.dispatch(
                "help", {**kwargs, "text": text}, background=True
            )
            if handled:
                return {"action": "abort"}
        return {"action": "continue"}

    async def _handle_notice(self, target: Target, message: dict) -> dict:
        """Dispatch adapter notifications independently of interactive text sessions."""
        info = message.get("message_info") or message
        extra = info.get("additional_config") or {}
        notice = extra.get("napcat_notice_type")
        raw = extra.get("napcat_notice_payload")
        payload = raw if isinstance(raw, dict) else {}
        if notice in {"group_increase", "group_decrease"}:
            return self._handle_member_notice(target, info, notice, payload)
        poke = (
            notice == "notify"
            and extra.get("napcat_notice_sub_type") == "poke"
            and str(payload.get("target_id")) == target.account
        )
        if poke and target.group and target.user == target.account:
            actor = str(payload.get("operator_id") or payload.get("user_id") or "")
            if actor and actor != target.account:
                target = replace(target, user=actor)
        poke = poke and target.user != target.account
        if poke and self.private_limited(target):
            self.private_notice(target, poke=True)
            return {"action": "abort"}
        if (
            poke
            and self.option("avatar_poke")
            and self.enabled_for(target, {"喵喵:戳一戳", "戳一戳"})
        ):
            self.enqueue(
                target,
                partial(
                    self._reply_to_poke,
                    target,
                    str(info.get("message_id") or message.get("message_id") or ""),
                ),
            )
            return {"action": "abort"}
        return {"action": "continue"}

    def _handle_member_notice(
        self, target: Target, info: dict, notice: str, payload: dict
    ) -> dict:
        """Select the affected member from OneBot, independently of the operator."""
        member_id = str(payload.get("user_id") or "").strip()
        if (
            not target.account
            or not target.group
            or not re.fullmatch(r"[1-9][0-9]*", member_id)
            or ("group_id" in payload and str(payload["group_id"]) != target.group)
            or ("self_id" in payload and str(payload["self_id"]) != target.account)
        ):
            return {"action": "continue"}
        target = replace(target, user=member_id)
        if member_id == target.account:
            if (
                notice == "group_increase"
                and self.config.auto_quit
                and self.enabled_for(target, {"notice"})
            ):
                self.enqueue(target, partial(self.leave_small_group, target))
                return {"action": "abort"}
            return {"action": "continue"}
        if (
            notice == "group_increase"
            and self.config.welcome
            and self.enabled_for(target, {"欢迎新人"})
        ):
            now = time.monotonic()
            self.welcome_until = {
                group: expiry for group, expiry in self.welcome_until.items() if expiry > now
            }
            if target.group not in self.welcome_until:
                self.welcome_until[target.group] = now + 30
                self.enqueue(
                    target,
                    partial(
                        self.chat_tools.send_parts,
                        self,
                        target,
                        [
                            {"type": "at", "data": {"qq": member_id}},
                            {"type": "text", "data": {"text": "欢迎新人！"}},
                        ],
                    ),
                )
            return {"action": "abort"}
        if (
            notice == "group_decrease"
            and self.config.farewell
            and self.enabled_for(target, {"退群通知"})
        ):
            user = info.get("user_info") or {}
            name = ""
            if str(user.get("user_id") or "") == member_id:
                name = user.get("user_cardname") or user.get("user_nickname") or ""
            self.enqueue(target, partial(self._send_farewell, target, str(name)))
            return {"action": "abort"}
        return {"action": "continue"}

    async def _send_farewell(self, target: Target, name: str) -> None:
        from maibot_yunzai_services.chat_tools import API

        if not name.strip() or name.strip() == target.user:
            member = None
            try:
                member = await asyncio.wait_for(
                    self.ctx.api.call(
                        API + "group.get_group_member_info",
                        group_id=target.group,
                        user_id=target.user,
                        no_cache=False,
                    ),
                    timeout=3,
                )
            except Exception as error:
                self.ctx.logger.debug("退群成员资料读取失败 %s", type(error).__name__)
            name = ""
            if isinstance(member, dict) and str(member.get("user_id") or "") == target.user:
                name = str(member.get("card") or member.get("nickname") or "").strip()
        name = name.strip()
        label = f"{name}({target.user})" if name and name != target.user else target.user
        await self.deliver(target, label + " 退群了")

    def wiki_command(self, target: Target, text: str) -> tuple[str, str] | None:
        """Resolve an enabled character wiki alias before claiming its message."""
        game, command = split_game(text.removeprefix("喵喵"))
        wiki = WIKI_QUERY.fullmatch(command)
        if not wiki or game == "zzz" or BARE_TALENT_LIST.fullmatch(command):
            return None
        name, mode = wiki.groups()
        setting = "char_wiki" if mode in {"图鉴", "资料"} else "char_talent"
        if not self.option(setting):
            return None
        if "开拓者" in name:
            game = "sr"
        character = resolve_for_account(self.game.store, target.account, name, game)
        if not character:
            return None
        return character[0], name + mode

    def bare_profile_text(self, target: Target, text: str) -> str | None:
        """Match original prefixless profile commands before host command dispatch."""
        if text.startswith(("#", "*", "/", "%")):
            return None
        game, cmd = split_game(text)
        cmd = cmd.strip()
        if game == "zzz":
            return None
        prefix = "星铁" if game == "sr" else ""
        if BARE_TALENT_LIST.fullmatch(cmd):
            return prefix + cmd
        if strategy.material_role(self.game.store, target, game, cmd):
            return prefix + cmd
        if wiki := self.wiki_command(target, text):
            wiki_game, command = wiki
            return ("星铁" if wiki_game == "sr" else "") + command
        panel = BARE_PANEL.fullmatch(cmd)
        if not panel:
            return None
        name = re.sub(r"老婆|老公", "", panel["name"]).strip()
        query_name = name
        if panel["mode"] in {"详细", "详情", "面板", "面版"}:
            query_name = name.replace("更新", "").strip()
        if not query_name or not resolve_for_account(self.game.store, target.account, query_name, game):
            return None
        uid = " " + panel["uid"] if panel["uid"] else ""
        return prefix + name + panel["mode"] + uid + (panel["change"] or "")

    @HookHandler(
        "chat.receive.before_process",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
        timeout_ms=45000,
    )
    async def followup(self, **kwargs):
        if self.help_pilot_active:
            if await self._private_binding_pilot(kwargs):
                return {"action": "abort"}
            if self.config.panel_pilot_require_raw_text:
                message = kwargs.get("message") or {}
                event = {**kwargs, "text": message.get("processed_plain_text")}
                target = Target.read(event)
                if phrase_pilot.route(self, target, event):
                    return {"action": "abort"}
                if self.allowed(target) and self.pilot_group_family(
                    target, event, addressed_to_bot=True
                ):
                    return {"action": "abort"}
                family = self.pilot_group_family(target, event)
                if family:
                    handled, _, _ = await self.dispatch(
                        family, event, background=True, pilot_handoff=True
                    )
                    if handled:
                        return {"action": "abort"}
            return {"action": "continue"}
        target = Target.read(kwargs)
        key = target.conversation
        waiting = self.game.pending.get(key)
        if not self.allowed(target):
            return {"action": "continue"}
        message = kwargs.get("message") or {}
        if message.get("is_notify"):
            info = message.get("message_info") or message
            notice = (info.get("additional_config") or {}).get("napcat_notice_type")
            attachment_notice = notice in {"offline_file", "group_upload"}
            private_file = notice == "offline_file" and self.private_limited(target)
            if not (
                private_file or (attachment_notice and waiting and waiting.kind == "file")
            ):
                return await self._handle_notice(target, message)
        parts = list(
            segments(message.get("raw_message") or message.get("message_segment"))
        )
        if not message.get("is_notify") and target.user != target.account:
            self.status.record(
                target, "receive", [p.get("type", "text") for p in parts]
            )
        file = next(
            (part.get("data") for part in parts if part.get("type") == "file"), None
        )
        content = "".join(
            str(p["data"].get("text", "") if isinstance(p["data"], dict) else p["data"])
            for p in parts
            if p.get("type") == "text"
        )
        if message.get("is_notify"):
            # The adapter renders a file notice as text plus a file segment.
            # Only the attachment belongs to the open import session.
            content = ""
        if not target.group and not message.get("is_notify") and re.fullmatch(
            r"#取消共享查询ck", content.strip(), re.I
        ):
            reply = self.game.public_queries.settings(target, "取消共享查询ck")
            self.enqueue(target, partial(self.deliver, target, reply))
            return {"action": "abort"}
        if self.private_limited(target):
            if file is not None:
                name = str(file.get("name", "")) if isinstance(file, dict) else ""
                if not re.search(r"\.txt|xlsx|json", name, re.IGNORECASE):
                    self.private_notice(target)
                    return {"action": "abort"}
                if not (
                    waiting
                    and waiting.kind == "file"
                    and waiting.expires > time.monotonic()
                ):
                    return {"action": "continue"}
            elif not self.private_text_allowed(content):
                if (
                    (
                        waiting
                        and waiting.kind == "uid"
                        and waiting.expires > time.monotonic()
                        and re.fullmatch(r"[1-9][0-9]{7,9}", content.strip())
                    )
                    or self.bare_profile_text(target, content.strip())
                    or ORIGINAL.fullmatch(content.strip())
                ):
                    self.private_notice(target)
                    return {"action": "abort"}
                return {"action": "continue"}
        if (
            not message.get("is_notify")
            and re.fullmatch(r"#?撤回", content.strip())
            and self.addressed(target, message, parts, False)
        ):
            info = message.get("message_info") or message
            handled = self.chat_tools.recall(
                self,
                target,
                parts,
                str(info.get("message_id") or message.get("message_id") or ""),
                info.get("reply_id") or message.get("reply_id"),
            )
            return {"action": "abort" if handled else "continue"}
        if (
            not message.get("is_notify")
            and parts
            and (
                target.owner in self.chat_tools.repeat_timeouts
                or (content.strip() == "#复读" and self.addressed(target, message, parts, False))
            )
            and self.chat_tools.repeat(
                self,
                target,
                content.strip(),
                parts,
                str((message.get("message_info") or message).get("message_id")
                    or message.get("message_id") or ""),
            )
        ):
            return {"action": "abort"}
        if "authkey=" in content and "https://" in content:
            try:
                url = gacha_link.official_url(content)
                customer = payments.is_customer(url)
                if target.group:
                    result = "请撤回链接，并在私聊中发送。"
                elif customer:
                    result = (
                        self.start_pay_report(target, payments.key_from(content))
                        if self.enabled_for(target, {"充值记录"})
                        else "充值查询已关闭"
                    )
                elif not self.enabled_for(target, {"抽卡记录"}):
                    result = "抽卡记录已关闭"
                elif target.owner in self.gacha_jobs:
                    result = "正在更新抽卡记录，请稍候。"
                else:
                    link = gacha_link.parse_link(content)
                    self.gacha_jobs[target.owner] = asyncio.create_task(
                        self.sync_wishes(target, link)
                    )
                    result = None
            except ValueError as error:
                result = self.safe_error(error)
            if result:
                self.enqueue(target, partial(self.deliver, target, result))
            return {"action": "abort"}
        if waiting and waiting.kind == "cookie-public" and content.strip():
            if waiting.expires <= time.monotonic():
                self.game.pending.pop(key, None)
                reply = "绑定会话已过期，请重新发起指令。"
            elif target.group or target.user not in self.config.owners:
                self.game.pending.pop(key, None)
                reply = "只有主人可在私聊中配置公共查询授权"
            elif not self.enabled_for(target, {"配置"}):
                self.game.pending.pop(key, None)
                return {"action": "abort"}
            elif not (
                re.search(r"(?:^|;)\s*ltoken(?:_v2)?=[^;\s]+", content)
                and re.search(
                    r"(?:^|;)\s*(?:ltuid(?:_v2)?|ltmid_v2|account_mid_v2)=[^;\s]+",
                    content,
                )
            ):
                reply = "cookie错误，请发送正确的cookie"
            else:
                self.game.pending.pop(key, None)
                self.enqueue(target, partial(self._finish_input, target, waiting, None, content))
                return {"action": "abort"}
            self.enqueue(target, partial(self.deliver, target, reply))
            return {"action": "abort"}
        if cookie_action := self._handle_cookie_input(target, waiting, content):
            return {"action": cookie_action}
        nickname = ""
        if (
            not waiting
            and not message.get("is_notify")
            and target.user != target.account
            and target.group
        ):
            opts = self.group_options(target)
            names = opts.get("botAlias") or []
            if isinstance(names, str):
                names = [names]
            nickname = next(
                (
                    v
                    for v in names
                    if isinstance(v, str) and v and content.startswith(v)
                ),
                "",
            )
            if not self.addressed(target, message, parts, bool(nickname)):
                return {"action": "continue"}
            draft = self.chat_tools.draft_for(target)
            active_draft = draft and draft.expires > time.monotonic()
            if not active_draft and (routed := await self.group_query(kwargs, parts, nickname)):
                return {"action": "abort" if routed[0] else "continue"}
            if nickname and not active_draft:
                content = content[len(nickname) :].lstrip()
                named_command = (
                    content if self.chat_tools.draft_for(target) is not None
                    else normalize_prefix(content, slash_to_hash=self.config.slash_to_hash)
                )
                for family, pattern in COMMANDS.items():
                    command = named_command if re.fullmatch(pattern, named_command) else content
                    if re.fullmatch(pattern, command):
                        handled, _, _ = await self.dispatch(
                            family, {**kwargs, "text": command, "alias_mentioned": True}
                        )
                        if handled:
                            return {"action": "abort"}
                        break
        if not waiting:
            info = message.get("message_info") or message
            if not message.get("is_notify") and target.user != target.account:
                if self._resume_uid_in_another_chat(target, content, parts):
                    return {"action": "abort"}
                plain = content.strip()
                in_draft = self.chat_tools.draft_for(target) is not None
                command = (
                    plain if in_draft
                    else normalize_prefix(plain, slash_to_hash=self.config.slash_to_hash)
                )
                reserved = any(re.fullmatch(pattern, plain) for pattern in COMMANDS.values())
                calendar = calendar_command(plain)
                guide = re.fullmatch(r"#?" + strategy.PATTERN, plain)
                family = None
                if (
                    calendar
                    or guide
                    or re.fullmatch(news.PATTERN, plain)
                    or re.fullmatch(r"#" + MANUAL_PUSH, plain)
                ):
                    family = "community"
                elif note_command(plain) or diary.query_command(plain):
                    family = "account"
                elif not in_draft and strategy.material_role(self.game.store, target, *split_game(command)):
                    family = "profile"
                if not in_draft and family:
                    handled, _, _ = await self.dispatch(
                        family,
                        {
                            **kwargs,
                            "text": command if family == "profile" else plain,
                            "alias_mentioned": bool(nickname),
                        },
                    )
                    if handled:
                        return {"action": "abort"}
                if (
                    self.enabled_for(
                        target,
                        (
                            {"上传角色写真", "喵喵:角色面板", "角色面板"}
                            if "面板" in command
                            else {"上传角色写真", "喵喵:角色查询"}
                        ),
                    )
                    and not in_draft
                ):
                    if gallery_command := self.cards.gallery.match_command(
                        target, command
                    ):

                        async def handle_gallery() -> None:
                            try:
                                await self.cards.gallery.handle(
                                    self, target, gallery_command, parts
                                )
                            except (ValueError, OSError) as error:
                                await self.deliver(
                                    target,
                                    self.safe_error(error)
                                    if isinstance(error, ValueError)
                                    else "图库读取失败",
                                )

                        self.enqueue(target, handle_gallery)
                        return {"action": "abort"}
                if command != plain and not reserved and all(
                    part.get("type") == "text"
                    or (part.get("type") == "at" and at_user(part) == target.account)
                    for part in parts
                ):
                    for family, pattern in COMMANDS.items():
                        if not re.fullmatch(pattern, command):
                            continue
                        if family == "profile":
                            _, candidate = split_game(command)
                            if (
                                WIKI_QUERY.fullmatch(candidate)
                                and not BARE_TALENT_LIST.fullmatch(candidate)
                                and not self.wiki_command(target, command)
                            ):
                                break
                        handled, _, _ = await self.dispatch(
                            family,
                            {**kwargs, "text": command, "alias_mentioned": bool(nickname)},
                            background=family in {"chronicle", "community"},
                        )
                        if handled:
                            return {"action": "abort"}
                        break
                if self.chat_tools.draft_for(target) is None and not reserved:
                    if profile_text := self.bare_profile_text(target, content.strip()):
                        handled, _, _ = await self.dispatch(
                            "profile",
                            {
                                **kwargs,
                                "text": profile_text,
                                "alias_mentioned": bool(nickname),
                            },
                        )
                        if handled:
                            return {"action": "abort"}
                    if (
                        self.option("char_pic")
                        and self.enabled_for(target, {"喵喵:角色资料"})
                        and (
                            character := self.cards.photo_character(target, command)
                        )
                    ):
                        extra = self.option("char_pic_se")
                        source_id = str(
                            message.get("message_id") or info.get("message_id") or ""
                        )

                        async def send_photo() -> None:
                            photo = await asyncio.to_thread(
                                self.cards.photo, target, character, extra
                            )
                            await self.deliver(target, photo, source_id)

                        self.enqueue(target, send_photo)
                        return {"action": "abort"}
                    source_id = str(
                        message.get("message_id") or info.get("message_id") or ""
                    )
                    if ORIGINAL.fullmatch(command) and self.enabled_for(
                        target, {"喵喵:角色查询", "角色原图", "角色查询"}
                    ):
                        refs = self.cards.reply_ids(parts)
                        peer = target.account, self.cards.peer(target)
                        if any(
                            (*peer, ref) in self.pending_card_originals for ref in refs
                        ) or self.cards.has_original_reference(target, refs):
                            owner = target.user in self.config.owners
                            permission = self.option("original_pic")

                            async def send_original() -> None:
                                original = await asyncio.to_thread(
                                    self.cards.original,
                                    target,
                                    parts,
                                    owner or permission not in {0, 2},
                                    owner or permission not in {0, 1},
                                )
                                if isinstance(original, bytes):
                                    await self.chat_tools.send_parts(
                                        self,
                                        target,
                                        [{"type": "image", "data": {
                                            "file": "base64://" + base64.b64encode(original).decode()
                                        }}],
                                        delay=30,
                                    )
                                elif original is not None:
                                    await self.deliver(target, original, source_id)

                            self.enqueue(target, send_original)
                            return {"action": "abort"}
                    elif self._matches_character_card(target, command):
                        game, cmd = split_game(command)
                        self._enqueue_character_card(target, game, cmd, source_id)
                        return {"action": "abort"}
                try:
                    handled = await self.chat_tools.handle(
                        self,
                        target,
                        content,
                        parts,
                        str(info.get("message_id") or message.get("message_id") or ""),
                        reserved,
                    )
                except (ValueError, TypeError, RuntimeError) as error:
                    self.ctx.logger.warning("消息操作失败 %s", type(error).__name__)
                    await self.deliver(
                        target,
                        (
                            self.safe_error(error)
                            if isinstance(error, ValueError)
                            else "QQ 消息操作失败"
                        ),
                    )
                    handled = True
                if handled:
                    return {"action": "abort"}
            return {"action": "continue"}
        if waiting.expires <= time.monotonic():
            self.game.pending.pop(key, None)
            return {"action": "continue"}
        if waiting.kind == "alias":
            if not content.strip() or any(
                p.get("type") in {"image", "at"} for p in parts
            ):
                reply = "设置错误：请发送正确内容"
            else:
                self.game.pending.pop(key, None)
                reply = aliases.add(
                    self.game.store, target, waiting.game, waiting.subject, content
                )
            self.enqueue(target, partial(self.deliver, target, reply))
            return {"action": "abort"}
        if waiting.kind == "uid":
            if not content.strip():
                return {"action": "continue"}
            if not self._whole_uid_input(content, parts):
                send = self._mention_sender if target.group else self.deliver
                self.enqueue(
                    target, partial(send, target, GAMES[waiting.game] + "UID输入错误")
                )
                return {"action": "abort"}
        if waiting.kind == "file":
            link = record_file_link.extract_file_link(content)
            if not (file or link):
                return {"action": "continue"}
            content = link
        if waiting.kind.startswith("cookie") and (target.group or "=" not in content):
            return {"action": "continue"}
        timers = {"file": self.file_timeouts, "uid": self.uid_timeouts}.get(waiting.kind)
        if timers is not None and (timer := timers.pop(key, None)):
            timer.cancel()
        del self.game.pending[key]
        self.enqueue(target, partial(self._finish_input, target, waiting, file, content))
        return {"action": "abort"}

    async def _private_binding_pilot(self, kwargs: dict) -> bool:
        """Handle the designated user's own binding before general chat processing."""
        user = self.config.private_binding_pilot_user
        if not user or not self.config.plugin.enabled:
            return False
        target = Target.read(kwargs)
        if (
            target.platform != "qq"
            or target.group
            or target.user != user
            or not target.account
            or target.account != os.getenv("YUNZAI_PANEL_PILOT_ACCOUNT")
            or target.account == target.user
        ):
            return False
        message = kwargs.get("message") or {}
        if message.get("is_notify"):
            return False
        info = message.get("message_info") or {}
        extra = info.get("additional_config") or {}
        parts = list(
            segments(message.get("raw_message") or message.get("message_segment"))
        )
        content = []
        for part in parts:
            data = part.get("data")
            value = data.get("text") if isinstance(data, dict) else data
            if part.get("type") == "text" and isinstance(value, str):
                content.append(value)
        command = "".join(content)
        pure_text = extra.get("snowluma_onebot_text_only") is True and len(
            content
        ) == len(parts)
        enabled = self.enabled_for(target, {"用户绑定"})
        if command == "#绑定CK" and pure_text and enabled:
            reply = await self.game.account(target, "gs", command[1:])
            self.enqueue(target, partial(self.deliver, target, reply))
            return True
        if not re.search(
            r"(?i)(?<![\w-])(?:_MHYUUID|ltoken(?:_v2)?|"
            r"cookie_token(?:_v2)?|stoken(?:_v2)?)\s*=",
            command,
        ):
            return False
        key = target.conversation
        waiting = self.game.pending.get(key)
        if waiting and waiting.kind == "cookie":
            if waiting.expires <= time.monotonic():
                self.game.pending.pop(key, None)
            elif pure_text and enabled:
                if self._handle_cookie_input(target, waiting, command) == "abort":
                    return True
        self.enqueue(
            target,
            partial(self.deliver, target, "请先发送【#绑定CK】，收到提示后再发送本人 Cookie。"),
        )
        return True

    def _handle_cookie_input(
        self, target: Target, waiting: Awaiting | None, content: str
    ) -> str | None:
        # A pasted Cookie header may be wrapped as one quoted string.
        content = content.strip(" \t")
        if len(content) >= 2 and content[0] in {"'", '"'} and content[-1] == content[0]:
            content = content[1:-1].strip(" \t")
        token = re.search(r"(?:^|;)\s*ltoken(?:_v2)?=([^;\s]+)", content)
        identity = re.search(
            r"(?:^|;)\s*(?:ltuid(?:_v2)?|login_uid|ltmid_v2|account_id_v2)=[^;\s]+",
            content,
        )
        cookie_token = re.search(r"(?:^|;)\s*cookie_token(?:_v2)?=[^;\s]+", content)
        cookie_field = re.search(r"(?:^|;)\s*(?:_MHYUUID|ltoken(?:_v2)?)=", content)
        if not cookie_field:
            return None
        if target.user == target.account:
            return "continue"
        if target.group:
            if not (token and identity):
                return "continue"
            self.enqueue(target, partial(self._mention_sender, target, "请私聊发送Cookie"))
            return "abort"
        key = target.conversation
        cookie_session = waiting and waiting.kind.startswith("cookie")
        feature = "配置" if cookie_session and waiting.kind == "cookie-public" else "用户绑定"
        if not self.enabled_for(target, {feature}):
            return "abort"
        if cookie_session and waiting.expires <= time.monotonic():
            self.game.pending.pop(key, None)
            reply = "绑定会话已过期，请重新发起指令。"
        elif not (token and identity):
            reply = "绑定Cookie失败\n请先【登录米游社】或【登录通行证】再获取Cookie"
        elif not cookie_token and not (cookie_session and waiting.kind == "cookie-public"):
            reply = "发送Cookie不完整\n请退出米游社【重新登录】，刷新完整Cookie"
        else:
            session = self.game.pending.pop(key) if cookie_session else Awaiting("cookie", "gs", 0)
            self.enqueue(target, partial(self._finish_input, target, session, None, content))
            return "abort"
        self.enqueue(target, partial(self.deliver, target, reply))
        return "abort"

    async def _reply_to_poke(self, target: Target, message_id: str) -> None:
        result = await self.cards.display(
            self.game, target, "gs", "", self.option("char_pic_se"), True
        )
        await self.deliver(target, result, message_id)

    async def _mention_sender(self, target: Target, text: str) -> None:
        await self.chat_tools.send_parts(self, target, [
            {"type": "at", "data": {"qq": target.user}},
            {"type": "text", "data": {"text": "\n" + text}},
        ])

    @staticmethod
    def _whole_uid_input(content: str, parts: list[dict]) -> bool:
        return bool(re.fullmatch(r"[1-9][0-9]{7,9}", content.strip())) and all(
            part.get("type") in {"text", "reply"} for part in parts
        )

    def _resume_uid_in_another_chat(
        self, target: Target, content: str, parts: list[dict]
    ) -> bool:
        if not self._whole_uid_input(content, parts) or not self.enabled_for(
            target, {"用户绑定"}
        ):
            return False
        now = time.monotonic()
        draft = self.chat_tools.draft_for(target)
        if draft and draft.expires > now:
            return False
        owner = target.owner
        origins = [
            (origin, pending)
            for origin, pending in self.game.pending.items()
            if origin[0] == owner and pending.kind == "uid" and pending.expires > now
        ]
        if len(origins) != 1:
            return False
        origin, pending = origins[0]
        del self.game.pending[origin]
        if timer := self.uid_timeouts.pop(origin, None):
            timer.cancel()
        self.enqueue(target, partial(self._finish_input, target, pending, None, content))
        return True

    def _schedule_file_timeout(self, target: Target, source_id) -> None:
        self._schedule_input_timeout(target, source_id, self.file_timeouts)

    def _schedule_input_timeout(
        self, target: Target, source_id, timers: dict[tuple, asyncio.TimerHandle]
    ) -> None:
        key = target.conversation
        if old := timers.pop(key, None):
            old.cancel()
        waiting = self.game.pending[key]

        def expire() -> None:
            if timers.get(key) is not timer:
                return
            timers.pop(key, None)
            if self.game.pending.get(key) is not waiting:
                return
            del self.game.pending[key]
            text = "操作超时已取消"
            if source_id:
                parts = [
                    {"type": "reply", "data": {"id": str(source_id)}},
                    {"type": "text", "data": {"text": text}},
                ]
                self.enqueue(target, partial(self.chat_tools.send_parts, self, target, parts))
            else:
                self.enqueue(target, partial(self.deliver, target, text))

        timer = asyncio.get_running_loop().call_later(
            max(0, waiting.expires - time.monotonic()), expire,
        )
        timers[key] = timer

    async def _finish_input(self, target, waiting, file, content) -> None:
        instructions = None
        try:
            if waiting.kind == "uid":
                text = await self.game.account(target, waiting.game, "绑定" + content.strip())
            elif waiting.kind == "file":
                filename = record_file_link.import_filename(
                    content, target.user, filename=file.get("name", "") if file else ""
                )
                if file:
                    if content and not file.get("url"):
                        file = {**file, "url": content}
                    raw = await attachment(
                        self.ctx, file, self.config.peer_cache, self.config.mounted_cache, target,
                    )
                else:
                    raw = await asyncio.to_thread(record_file_link.read_file_link, content)
                imported = await asyncio.to_thread(
                    self.game.store.import_record_report,
                    target.owner,
                    raw,
                    None if waiting.subject == "all-games" else waiting.game,
                )
                lines = []
                for game, pools in imported.items():
                    lines.append(f"{filename}，{GAMES[game]}记录导入成功")
                    for pool in sorted(pools, key=int):
                        label = {"12": "武器", "22": "武器联动"}.get(pool) or POOL_LABELS[pool]
                        lines.append(f"{label}记录：{pools[pool]}条")
                text = "\n".join(lines)
            elif waiting.kind == "cookie-public":
                if target.group or target.user not in self.config.owners:
                    text = "只有主人可在私聊中配置公共查询授权"
                else:
                    text = await self.game.public_queries.configure(target, content)
            else:
                roles = await bind_game_roles(
                    self.game.vault, target.owner, content, waiting.kind == "cookie-os"
                )
                text, instructions = binding_replies(roles)
        except Exception as error:
            self.ctx.logger.warning("后续消息处理失败 %s", type(error).__name__)
            if waiting.kind in {"cookie", "cookie-os"}:
                from genshin.errors import InvalidCookies

                if isinstance(error, InvalidCookies):
                    if type(error.retcode) is int:
                        self.ctx.logger.warning("绑定账号校验返回码 %d", error.retcode)
                    text = "绑定Cookie失败：Cookie错误"
                elif type(error) is ValueError and str(error) == "账号没有可绑定的游戏角色":
                    text = "绑定Cookie失败：账号没有可绑定的游戏角色"
                else:
                    text = "绑定Cookie失败，请检查登录状态与服务连通性后重试"
            elif waiting.kind == "cookie-public":
                text = "配置公共cookie错误：请检查国服授权和服务连通性"
            elif waiting.kind == "file" and isinstance(error, (json.JSONDecodeError, UnicodeDecodeError)):
                text = f"{filename},json格式错误"
            elif isinstance(error, ValueError) and waiting.kind == "file":
                text = self.safe_error(error)
            else:
                text = "处理失败，请检查附件挂载或账号状态后重新发起指令。"
        await self.deliver(target, text)
        if waiting.kind == "file" and target.group:
            await self._mention_sender(target, "已收到文件，请撤回")
        if instructions:
            await self.deliver(target, instructions)


def create_plugin() -> YunzaiPlugin:
    """Create the SDK entry point."""
    return YunzaiPlugin()
