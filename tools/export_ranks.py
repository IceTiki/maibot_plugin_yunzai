"""Export a selected game-data namespace from a read-only Valkey snapshot."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import date
from pathlib import Path


def query(cli: list[str], *args: str) -> list[str]:
    result = subprocess.run([*cli, "--raw", *args], capture_output=True, check=True)
    lines = result.stdout.decode().splitlines()
    if any(
        line.startswith(("ERR ", "NOAUTH ", "WRONGTYPE ", "NOPERM ")) for line in lines
    ):
        raise ValueError("无法读取快照，请检查 Valkey 实例和访问权限")
    return lines


def export_simulations(cli: list[str]) -> dict:
    """Read only unexpired simulated wish counters, preserving their expiry times."""
    sessions = []
    prefix = "Yz:genshin:gacha:"
    for key in sorted(set(query(cli, "--scan", "--pattern", prefix + "*"))):
        match = re.fullmatch(prefix + r"(private|[0-9]+):([0-9]+)", key)
        if not match:
            continue
        captured = int(time.time())
        ttl = int(query(cli, "TTL", key)[0])
        if ttl == -2:
            continue
        if not 0 <= ttl <= 14 * 86400:
            raise ValueError("模拟十连记录的有效期不符合原版格式")
        raw = query(cli, "GET", key)
        if raw and raw[0]:
            sessions.append(
                {
                    "chat": match[1],
                    "user": match[2],
                    "expires": captured + ttl,
                    "state": json.loads(raw[0]),
                }
            )
    return {"version": 1, "sessions": sessions}


def export_status(cli: list[str], account: str, before: str) -> dict:
    """Read only the selected bot's daily TRSS event and send-attempt counters."""
    if not re.fullmatch(r"[1-9][0-9]*", account or ""):
        raise ValueError("请指定数字机器人账号")
    if not before or date.fromisoformat(before).isoformat() != before:
        raise ValueError("请指定 YYYY-MM-DD 格式的截止日")
    days: dict[str, dict[str, int]] = {}
    for direction, field in (("receive", "received"), ("send", "sent")):
        prefix = f"Yz:count:{direction}:msg:bot:{account}:"
        keys = {}
        for key in sorted(
            set(query(cli, "--scan", "--pattern", prefix + "????:??:??"))
        ):
            if not re.fullmatch(re.escape(prefix) + r"[0-9]{4}:[0-9]{2}:[0-9]{2}", key):
                continue
            day = date.fromisoformat(key[len(prefix) :].replace(":", "-")).isoformat()
            if day < before:
                keys[key] = day
        names = list(keys)
        for start in range(0, len(names), 128):
            batch = names[start : start + 128]
            values = query(cli, "MGET", *batch)
            if len(values) != len(batch):
                raise ValueError("Valkey 状态快照读数不完整")
            for key, raw in zip(batch, values):
                if not re.fullmatch(r"[0-9]{1,19}", raw) or int(raw) > 2**63 - 1:
                    raise ValueError("Valkey 状态计数格式错误")
                days.setdefault(keys[key], {"received": 0, "sent": 0})[field] = int(raw)
    return {"version": 1, "account": account, "before": before, "days": days}


def export(cli: list[str]) -> dict:
    """Read group rankings and UID ownership using read-only CLI operations."""
    groups = {}
    uid_owners = {}
    for key in sorted(set(query(cli, "--scan", "--pattern", "miao:rank:*"))):
        owner_key = re.fullmatch(r"miao:rank:uid-info:([1-9][0-9]{7,9})", key)
        if owner_key:
            raw = query(cli, "GET", key)
            if raw and raw[0]:
                info = json.loads(raw[0])
                qq = str(info.get("qq", "")) if isinstance(info, dict) else ""
                if re.fullmatch(r"[1-9][0-9]*", qq):
                    ttl = int(query(cli, "TTL", key)[0])
                    if ttl >= 0 or ttl == -1:
                        uid_owners[owner_key[1]] = {
                            "qq": qq,
                            "credential_rank": bool(
                                info.get("isSelfUid") or info.get("uidType") == "ck"
                            ),
                            "expires": int(time.time()) + ttl if ttl >= 0 else None,
                        }
            continue
        match = re.fullmatch(
            r"miao:rank:(\d+):(?:(cfg)|(?:mark|dmg|crit|valid):(\d{4}|\d{8}))", key
        )
        if not match:
            continue
        group = groups.setdefault(match[1], {"members": {}})
        if match[2]:
            raw = query(cli, "GET", key)
            if raw and raw[0]:
                setting = json.loads(raw[0])
                group.update(
                    enabled=not bool(int(setting.get("status", 0))),
                    started=int(setting.get("timestamp", 0)) // 1000,
                )
        else:
            ids = group["members"].setdefault(match[3], set())
            ids.update(
                uid
                for uid in query(cli, "ZRANGE", key, "0", "-1")
                if re.fullmatch(r"\d{8,10}", uid)
            )
    for group in groups.values():
        group["members"] = {k: sorted(v) for k, v in group["members"].items()}
    return {"version": 1, "groups": groups, "uid_owners": uid_owners}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--kind", choices=("ranks", "simulations", "status"), default="ranks"
    )
    parser.add_argument("--account", help="状态快照的机器人 QQ 账号")
    parser.add_argument("--before", help="状态快照截止日，不含该日")
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "cli",
        nargs=argparse.REMAINDER,
        help="valkey-cli, or docker exec CONTAINER valkey-cli",
    )
    args = parser.parse_args()
    cli = args.cli or ["valkey-cli"]
    if args.kind == "status":
        data = export_status(cli, args.account, args.before)
    else:
        data = export_simulations(cli) if args.kind == "simulations" else export(cli)
    with args.output.open("x", encoding="utf-8") as dest:
        json.dump(data, dest, ensure_ascii=False)
    print(
        "已导出",
        len(data.get("groups", data.get("sessions", data.get("days")))),
        "条记录",
    )
