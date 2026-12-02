"""The literal commands offered by the staged group cutover tools."""

import json
import re
from functools import cache, lru_cache
from pathlib import Path


PUBLIC_REFRESH_COMMANDS = {"#更新面板", "#原神更新面板", "#星铁更新面板", "*更新面板"}
GAME_QUERY_FAMILIES = {"#体力": "account", "#角色卡片": "chronicle"}
KEQING_MATERIAL_COMMANDS = {"#刻晴材料", "#刻晴突破"}


@cache
def group_query_families() -> dict[str, str]:
    """Return fixed, reviewed names for optional exact group cutover rules."""
    data_path = (
        Path(__file__).resolve().parents[1] / "engine/formal-gs-query-names.json"
    )
    data = json.loads(data_path.read_bytes())
    roles = data["roles"]
    without_damage = set(data["without_damage"])
    families = {
        **GAME_QUERY_FAMILIES,
        **dict.fromkeys(KEQING_MATERIAL_COMMANDS, "profile"),
    }
    for name in roles:
        for suffix in ("圣遗物", "图鉴", "命座"):
            families[f"#{name}{suffix}"] = "profile"
        if name not in without_damage:
            families[f"#{name}伤害"] = "profile"
            families[f"#群排名最强{name}"] = "community"
    return families


@cache
def _character_names() -> dict[str, set[str]]:
    catalog_path = Path(__file__).resolve().parents[1] / "engine/card-aliases.json"
    catalog = json.loads(catalog_path.read_bytes())
    return {
        game: {entry["name"] for entry in catalog[game]["chars"].values()}
        for game in ("gs", "sr")
    }


def pilot_command_family(command: str) -> str | None:
    """Classify complete public commands allowed in the cutover whitelist."""
    if command in PUBLIC_REFRESH_COMMANDS:
        return "profile"
    if family := group_query_families().get(command):
        return family
    match = re.fullmatch(r"#(星铁)?([^#\s]{1,32})面板", command)
    if match and match[2] in _character_names()["sr" if match[1] else "gs"]:
        return "profile"
    return None


def validate_panel_command(command: str) -> None:
    """Validate an exact cutover literal for both the plugin and the old guard."""
    if pilot_command_family(command) is None:
        raise ValueError(
            "请使用支持的完整试用指令（面板、已核验原神角色资料、群排名最强、#体力或#角色卡片）"
        )


def panel_commands(commands: list[str]) -> tuple[str, ...]:
    """Validate every command before accepting any member of the whitelist."""
    if not commands or not all(isinstance(command, str) for command in commands):
        raise ValueError("请指定至少一条完整的试用命令")
    for command in commands:
        validate_panel_command(command)
    return tuple(dict.fromkeys(commands))


@lru_cache(maxsize=4)
def pilot_whitelist(raw: str, *, legacy: bool = False) -> frozenset[str]:
    """Validate one exact environment value and cache its membership set."""
    try:
        commands = [raw] if legacy else json.loads(raw)
        if isinstance(commands, list):
            return frozenset(panel_commands(commands))
    except (ValueError, RecursionError):
        pass
    return frozenset()
