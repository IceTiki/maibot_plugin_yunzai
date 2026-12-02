"""Prepare a group-scoped Watch Dog v0.5 configuration for a staged cutover."""

from __future__ import annotations

import argparse
import copy
import re
import tomllib
from pathlib import Path


HELP_NAME = "喵喵:喵喵帮助"
BLOCK_NAME = "屏蔽喵喵插件命令"
PILOT_NAME = "交给麦麦云崽"
PATTERN_START = r"\A(?:"
PATTERN_END = r")\Z"


def help_commands(generic: bool = False) -> list[str]:
    """Enumerate the baseline help class's active aliases as exact QQ messages."""
    titles = ["命令", "帮助", "菜单", "help", "说明", "功能", "指令", "使用说明"]
    commands = ["喵喵" + title for title in titles] + ["喵喵版本"]
    if generic:
        commands.extend(titles)
    return [prefix + cmd for prefix in ("#", "/", "") for cmd in commands]


def release_help(defaults: dict, custom: dict, account: str, group: str) -> dict:
    """Disable the old help class only for the nominated bot and test group."""
    if not all(re.fullmatch(r"[0-9]+", value) for value in (group, account)):
        raise ValueError("试用需要指定数字群号与机器人账号")
    # TRSS merges top-level groups first, then overlays the four matching scopes.
    scopes = {str(k): v for src in (defaults, custom) for k, v in src.items()}
    key = f"{account}:{group}"
    effective = {}
    for scope in ("default", f"{account}:default", group, key):
        effective.update(scopes.get(scope) or {})
    old_disable = effective.get("disable") or []
    old_enable = effective.get("enable") or []
    if not isinstance(old_disable, list) or not isinstance(old_enable, list):
        raise ValueError("无法识别旧端群设置")
    if HELP_NAME in old_disable or (old_enable and HELP_NAME not in old_enable):
        raise ValueError("指定群原先就没有启用喵喵帮助")
    result = copy.deepcopy(custom)
    result[key] = {**(scopes.get(key) or {}), "disable": [*old_disable, HELP_NAME]}
    return result


def _literal_command(command: str) -> bool:
    return bool(re.fullmatch(r"[#*][^\s]{1,60}", command)) or command in help_commands(True)


def _block_index(rules: list[dict]) -> int | None:
    return next(
        (
            i for i, rule in enumerate(rules)
            if rule.get("name") == BLOCK_NAME
            and rule.get("action", {}).get("kind") == "block"
            and rule.get("enabled", True)
        ),
        None,
    )


def _pilot_commands(pattern: str) -> list[str]:
    if pattern.startswith('^(?:') and pattern.endswith(')$'):
        pattern = r"\A" + pattern[1:-1] + r"\Z"
    if not pattern.startswith(PATTERN_START) or not pattern.endswith(PATTERN_END):
        raise ValueError("试用放行规则不是本工具支持的精确命令格式")
    body = pattern[len(PATTERN_START) : -len(PATTERN_END)]
    commands = [
        re.sub(r"\\(.)", r"\1", literal)
        for literal in re.findall(r"(?:\\.|[^\\|])+", body)
    ]
    if not commands or any(not _literal_command(cmd) for cmd in commands):
        raise ValueError("试用放行规则不是本工具支持的精确命令格式")
    if "|".join(map(re.escape, commands)) != body:
        raise ValueError("试用放行规则不是本工具支持的精确命令格式")
    return commands


def _extend_pilot(
    config: dict, group: str, pilots: dict[str, str], commands: list[str]
) -> None:
    groups, routes = config["rule_groups"], config["routes"]
    conflict = "同名规则组无法确认为本工具生成的试用组"
    used = set()
    for index, route in enumerate(routes):
        pilot_keys = set(route["use"]) & pilots.keys()
        if not pilot_keys:
            continue
        original = {key: value for key, value in route.items() if key != "group"}
        original["use"] = [pilots.get(key, key) for key in route["use"]]
        if route["group"] != [group] or not any(
            ("*" in following["group"] or group in following["group"])
            and {key: value for key, value in following.items() if key != "group"}
            == original
            for following in routes[index + 1 :]
        ):
            raise ValueError(conflict)
        used.update(pilot_keys)
    if used != pilots.keys():
        raise ValueError(conflict)
    for pilot, base in pilots.items():
        rules = groups[pilot]
        if not isinstance(rules, list):
            raise ValueError(conflict)
        block = _block_index(rules)
        matches = [i for i, rule in enumerate(rules) if rule.get("name") == PILOT_NAME]
        if (
            base not in groups
            or _block_index(groups[base]) is None
            or block is None
            or len(matches) != 1
            or matches[0] >= block
        ):
            raise ValueError(conflict)
        rule = rules[matches[0]]
        conditions = rule.get("condition", [])
        if (
            rule.get("action") != {"kind": "native"}
            or not rule.get("enabled", True)
            or not isinstance(conditions, list)
            or len(conditions) != 1
            or not isinstance(conditions[0], dict)
            or conditions[0].get("kind") != "text_regex"
            or set(conditions[0]) != {"kind", "pattern"}
            or not isinstance(conditions[0]["pattern"], str)
        ):
            raise ValueError(conflict)
        old = _pilot_commands(conditions[0]["pattern"])
        added = sorted(set(commands) - set(old))
        if added:
            conditions[0]["pattern"] = (
                PATTERN_START + "|".join(map(re.escape, old + added)) + PATTERN_END
            )


def prepare(config: dict, group: str, commands: list[str]) -> dict:
    """Create or extend a generated pilot's exact commands without changing other rules."""
    if (
        not re.fullmatch(r"[0-9]+", group)
        or not commands
        or any(not _literal_command(cmd) for cmd in commands)
    ):
        raise ValueError("请指定数字群号和需要接管的完整命令")
    result = copy.deepcopy(config)
    groups = result["rule_groups"]
    suffix = f"_yunzai_{group}"
    pilots = {key: key.removesuffix(suffix) for key in groups if key.endswith(suffix)}
    if pilots:
        _extend_pilot(result, group, pilots, commands)
        return result
    substitutions = {}
    pattern = PATTERN_START + "|".join(map(re.escape, sorted(set(commands)))) + PATTERN_END
    for key, rules in list(groups.items()):
        index = _block_index(rules)
        if index is None or re.search(r"_yunzai_[0-9]+$", key):
            continue
        replacement = key + suffix
        pilot = copy.deepcopy(rules)
        pilot.insert(
            index,
            {
                "name": PILOT_NAME,
                "condition": [{"kind": "text_regex", "pattern": pattern}],
                "action": {"kind": "native"},
            },
        )
        groups[replacement] = pilot
        substitutions[key] = replacement
    routes = []
    for route in result["routes"]:
        if ("*" in route["group"] or group in route["group"]) and any(
            k in substitutions for k in route["use"]
        ):
            routes.append(
                {
                    **route,
                    "group": [group],
                    "use": [substitutions.get(k, k) for k in route["use"]],
                }
            )
        routes.append(route)
    if len(routes) == len(result["routes"]):
        raise ValueError("此群没有使用可识别的旧喵喵拦截规则")
    result["routes"] = routes
    return result


def main() -> None:
    import tomlkit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--group", required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--command", action="append")
    modes.add_argument("--help-class", action="store_true")
    parser.add_argument(
        "--generic-help", action="store_true", help="旧端已开启通用帮助时使用"
    )
    parser.add_argument(
        "--panel-command", action="append", help="在帮助试用范围内增加支持的精确命令，可重复指定"
    )
    parser.add_argument("--old-defaults", type=Path)
    parser.add_argument("--old-group-config", type=Path)
    parser.add_argument("--old-candidate", type=Path)
    parser.add_argument("--account")
    args = parser.parse_args()
    source = args.source.read_text("utf8")
    config = tomllib.loads(source)
    old_inputs = [
        args.old_defaults,
        args.old_group_config,
        args.old_candidate,
        args.account,
    ]
    old_yaml = None
    if any(old_inputs):
        if not args.help_class or not all(old_inputs):
            parser.error(
                "生成旧端候选时须选择完整帮助类并提供旧端群配置、默认配置、候选路径与机器人账号"
            )
        import yaml

        def load(path: Path) -> dict:
            return yaml.safe_load(path.read_text("utf8")) or {}

        old_config = release_help(
            load(args.old_defaults),
            load(args.old_group_config),
            args.account,
            args.group,
        )
        old_yaml = yaml.safe_dump(old_config, allow_unicode=True, sort_keys=False)
        if yaml.safe_load(old_yaml) != old_config:
            raise ValueError("旧端候选配置序列化核验失败")
        if (
            args.old_candidate.exists()
            or args.old_candidate.resolve() == args.candidate.resolve()
        ):
            raise ValueError("两个候选路径须彼此独立且未被占用")
    if args.generic_help and not args.help_class:
        parser.error("通用帮助选项须配合 --help-class")
    commands = help_commands(args.generic_help) if args.help_class else args.command
    if args.panel_command:
        if not args.help_class:
            parser.error("--panel-command 须与 --help-class 同时使用")
        if __package__:
            from .panel_cutover import panel_commands
        else:
            from panel_cutover import panel_commands

        try:
            commands.extend(panel_commands(args.panel_command))
        except ValueError as error:
            parser.error(str(error))
    try:
        candidate = prepare(config, args.group, commands)
    except ValueError as error:
        parser.error(str(error))
    if config["routes"] == candidate["routes"]:
        # Keep the existing presentation and comments when only extending a rule.
        document = tomlkit.parse(source)
        for key, rules in candidate["rule_groups"].items():
            for index, (old, new) in enumerate(zip(config["rule_groups"][key], rules)):
                if old != new:
                    document["rule_groups"][key][index]["condition"][0]["pattern"] = new[
                        "condition"
                    ][0]["pattern"]
        rendered = tomlkit.dumps(document)
    else:
        rendered = tomlkit.dumps(candidate)
    if tomllib.loads(rendered) != candidate:
        raise ValueError("候选配置序列化核验失败")
    with args.candidate.open("x", encoding="utf8") as handle:
        handle.write(rendered)
    if old_yaml is not None:
        with args.old_candidate.open("x", encoding="utf8") as handle:
            handle.write(old_yaml)


if __name__ == "__main__":
    main()
