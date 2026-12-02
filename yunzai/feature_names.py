"""Map native commands to the plugin names compared by the TRSS group loader."""

from __future__ import annotations

import re

from . import (
    abyss_stats,
    aliases,
    battle_summary,
    birthday,
    calculator,
    payments,
    strategy,
    tarot,
    tcg,
)
from .admin import ACCOUNT_ADMIN
from .chronicle import BLUEPRINT
from .exchange import PATTERN as CODES
from .game import (
    MIAO_LOG,
    NOTE_COMMANDS,
    TALENT_LIST,
    TODAY_MATERIAL,
    TODAY_TALENT_OVERLAP,
    genshin_log_mode,
    uses_genshin_count,
)
from .public_queries import PATTERN as PUBLIC_CK
from .rankings import RANK
from .status import PATTERN as STATUS


def names(family: str, cmd: str, miao_summary: bool = False, miao_stat: bool = False) -> set[str]:
    """Return the original plugin name and supported local configuration aliases."""
    if family == "help":
        return {"喵喵:喵喵帮助", "帮助"}
    if family == "simulation":
        return {"十连"}
    if family == "admin":
        if re.fullmatch(STATUS, cmd):
            return {"状态统计"}
        if re.fullmatch(ACCOUNT_ADMIN, cmd):
            return {"用户管理"}
        if cmd.startswith("喵喵"):
            return {"喵喵:喵喵设置"}
        if cmd in {"重启", "关机", "停机", "停止"}:
            return {"开机"}
        return {"发送日志" if cmd == "日志" else cmd}
    if family == "account":
        if re.fullmatch(birthday.PATTERN, cmd):
            return {"留影叙佳期"}
        if re.fullmatch(PUBLIC_CK, cmd, re.I):
            return {"配置"}
        if cmd in NOTE_COMMANDS:
            return {"体力查询"}
        if re.search("原石|星琼|札记|账本", cmd):
            return {"札记查询"}
        return {"用户绑定"}
    if family == "profile":
        if daily := TODAY_MATERIAL.fullmatch(cmd):
            if TODAY_TALENT_OVERLAP.fullmatch(daily["label"]):
                return {"喵喵:角色面板", "角色面板", "面板"}
            return {"喵喵:角色资料"}
        if re.fullmatch(TALENT_LIST, re.sub(r"\s*[1-9]\d{7,9}$", "", cmd)):
            return {"喵喵:角色面板", "角色面板", "面板"}
        if re.search(
            r"图鉴|资料|命座|命之座|星魂|行迹|(?:天赋|技能)$", cmd
        ) and not re.search("刷新|更新", cmd):
            return {"喵喵:角色资料"}
        if re.search("材料|素材|突破|培养", cmd):
            if re.match("今日|今天|明日|明天|每日|周|我的", cmd) or cmd.endswith(
                "养成材料"
            ):
                return {"喵喵:角色资料"}
            return {"角色素材"}
        return {"喵喵:角色面板", "角色面板", "面板"}
    if family == "history":
        if uses_genshin_count(cmd, miao_stat):
            return {"抽卡记录"}
        if re.fullmatch(payments.PATTERN, cmd):
            return {"充值记录"}
        if genshin_log_mode(cmd, miao_stat):
            return {"抽卡记录"}
        if (
            cmd.startswith("喵喵")
            or re.search("分析|统计", cmd)
            or (miao_stat and re.fullmatch(MIAO_LOG, cmd))
        ):
            return {"喵喵:抽卡统计", "抽卡统计"}
        return {"抽卡记录"}
    if family == "community":
        if cmd.startswith("喵喵别名"):
            return {"喵喵:喵喵别名"}
        if re.fullmatch(aliases.PATTERN, cmd):
            return {"别名设置"}
        if cmd.startswith(("养成计算", "培养计算")):
            return {"喵喵:角色面板", "角色面板"}
        if re.fullmatch(RANK, cmd):
            return {"喵喵:角色面板", "角色面板", "群排行"}
        if re.fullmatch(strategy.PATTERN, cmd):
            return {"米游社攻略"}
        if cmd.startswith("日历"):
            return {"喵喵:角色资料"}
        if "卡池" in cmd:
            return {"喵喵:抽卡统计", "抽卡统计"}
        if "体力推送" in cmd:
            return {"体力查询"}
        return {"米游社公告", "米游社资讯"}
    if family == "chronicle":
        if re.fullmatch(tarot.PATTERN, cmd) or re.fullmatch(abyss_stats.PATTERN, cmd):
            return {"喵喵:深渊统计"}
        if miao_summary and re.fullmatch(battle_summary.PATTERN, cmd):
            return {"喵喵:深渊统计"}
        if re.fullmatch(tcg.PATTERN, cmd):
            return {"七圣召唤卡组查询"}
        if re.fullmatch(calculator.PATTERN, cmd) or re.fullmatch(BLUEPRINT, cmd):
            return {"养成计算"}
        if re.fullmatch(CODES, cmd) or re.match(r"兑换码使用|cdk-u", cmd):
            return {"兑换码"}
        if cmd in {"邦布", "人偶"}:
            return {"邦布查询"}
        return {"角色查询"}
    return set()
