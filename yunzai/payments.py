"""原神客服充值统计。授权只用于本人的客服接口查询。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict
from datetime import datetime
from urllib.parse import parse_qs, urlencode
from urllib.request import Request, build_opener

from .gacha_link import DirectOnly, official_url
from .hoyo import Vault
from .media import MiaoView
from .store import UID

PATTERN = r"(?:更新)?(?:充值|消费)(?:记录|统计)(?:帮助)?"
GUIDE = "请私聊发送原神客服页面的完整链接。获取教程：https://b23.tv/K5qfLad"
ENDPOINT = "https://hk4e-api.mihoyo.com/common/hk4e_self_help_query/User/"
TIERS = (
    ("大月卡", 68, (680,)),
    ("小月卡", 30, (300,)),
    ("648", 648, (8080, 12960)),
    ("328", 328, (3880, 6560)),
    ("198", 198, (2240, 3960)),
    ("98", 98, (1090, 1960)),
    ("30", 30, (330, 600)),
    ("6", 6, (60, 120)),
)


def is_customer(url) -> bool:
    """Identify the service from the parsed official URL."""
    params = parse_qs(url.query)
    return (
        url.hostname == "user.mihoyo.com"
        or params.get("auth_appid") == ["csc"]
        or bool(
            re.search(
                r"user-game-search|bill-record-user|customer-claim|player-log",
                url.path + "#" + url.fragment,
            )
        )
    )


def key_from(text: str) -> str:
    url = official_url(text)
    params = parse_qs(url.query)
    key = params.get("authkey", [""])[0]
    if (
        not is_customer(url)
        or not (url.hostname or "").endswith(".mihoyo.com")
        or not 0 < len(key) <= 16000
        or params.get("game_biz", ["hk4e_cn"]) != ["hk4e_cn"]
    ):
        raise ValueError("请私聊发送国服原神客服页面的完整链接")
    return key


def read(method: str, key: str, cursor: str = "") -> dict:
    params = dict(
        selfquery_type=1,
        sign_type=2,
        auth_appid="csc",
        authkey_ver=1,
        game_biz="hk4e_cn",
        win_direction="portrait",
        bbs_auth_required="true",
        bbs_game_role_required="hk4e_cn",
        app_client="bbs",
        lang="zh-cn",
        csc_authkey_required="true",
        authkey=key,
        page_id=1,
    )
    if method != "GetUserInfo":
        params.update(add_type="produce", size=20, end_id=cursor)
    request = Request(
        ENDPOINT + method + "?" + urlencode(params),
        headers={"Referer": "https://webstatic.mihoyo.com/"},
    )
    try:
        with build_opener(DirectOnly()).open(request, timeout=15) as response:
            packet = json.loads(response.read(512 * 1024))
    except Exception:
        raise ValueError("充值查询服务暂时无法访问，请稍后重试") from None
    if packet.get("retcode") != 0 or not isinstance(packet.get("data"), dict):
        raise ValueError("客服链接已失效或不正确，请重新获取")
    return packet["data"]


def fetch(key: str, expected: str = "") -> dict:
    """Collect both logs and calculate monthly counts after a complete read."""
    uid = str(read("GetUserInfo", key).get("uid", ""))
    if not UID.fullmatch(uid) or (expected and uid != expected):
        raise ValueError("客服接口返回的 UID 与当前账号不一致")
    counts = defaultdict(lambda: [0] * len(TIERS))
    crystal = 0
    for method in ("GetCrystalLog", "GetPrimogemLog"):
        cursor = ""
        seen = set()
        for _ in range(2000):
            rows = read(method, key, cursor).get("list")
            if not isinstance(rows, list) or len(rows) > 20:
                raise ValueError("客服接口返回的分页数据异常")
            for row in rows:
                entry_id = str(row["id"])
                if entry_id in seen:
                    continue
                seen.add(entry_id)
                amount = int(row["add_num"])
                if method == "GetPrimogemLog" and amount != 680:
                    continue
                for i, (_, _, values) in enumerate(TIERS):
                    if amount in values:
                        month = datetime.fromisoformat(row["datetime"]).strftime(
                            "%Y-%m"
                        )
                        counts[month][i] += 1
                        if amount != 680:
                            crystal += amount
                        break
            if len(rows) < 20:
                break
            last = str(rows[-1]["id"])
            if not last.isdecimal() or (cursor and int(last) >= int(cursor)):
                raise ValueError("客服接口返回的分页游标异常")
            cursor = last
        else:
            raise ValueError("客服记录超过单次查询上限")
    if not counts:
        raise ValueError("未获取到您的任何充值数据")
    return {"uid": uid, "crystal": crystal, "months": dict(sorted(counts.items()))}


def view(summary: dict) -> MiaoView:
    if "monthData" in summary:
        # The old YAML stores month labels without years. Preserve their order.
        months = [(row["month"], row["payNum"]) for row in summary["monthData"]]
    else:
        counts_by_month = summary["months"]
        multi_year = len({month[:4] for month in counts_by_month}) > 1
        months = [
            (month if multi_year else str(int(month[-2:])) + "月", counts)
            for month, counts in counts_by_month.items()
        ]
    totals = [sum(counts[i] for _, counts in months) for i in range(len(TIERS))]
    bars = [
        {"type": month, "sales": sum(n * tier[1] for n, tier in zip(counts, TIERS))}
        for month, counts in months
    ]
    highest = max(bars, key=lambda row: row["sales"])
    top = [
        ("总消费", "￥" + str(sum(row["sales"] for row in bars))),
        ("总结晶", summary["crystal"]),
        ("消费最多", highest["type"]),
        (highest["type"] + "消费", "￥" + str(highest["sales"])),
    ]
    top.extend((tier[0], n) for tier, n in zip(TIERS, totals))
    return MiaoView(
        "payLog",
        {
            "game": "gs",
            "data": {
                "uid": summary["uid"],
                "topData": [{"title": k, "value": v} for k, v in top],
                "barData": bars,
                "pieData": [
                    {"name": tier[0], "value": n * tier[1]}
                    for tier, n in zip(TIERS, totals)
                    if n
                ],
            },
        },
    )


class Payments:
    def __init__(self, vault: Vault):
        self.vault = vault
        self.keys = {}
        with vault.store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS pay_reports(
                owner TEXT,uid TEXT,report BLOB,PRIMARY KEY(owner,uid))"""
            )

    def current(self, owner: str) -> str:
        bound = self.vault.uids(owner, "gs")
        if bound:
            return bound[0]
        with self.vault.store.connection() as db:
            row = db.execute(
                "SELECT uid FROM pay_reports WHERE owner=? ORDER BY rowid LIMIT 1",
                (owner,),
            ).fetchone()
        return row[0] if row else ""

    async def refresh(self, owner: str, key: str, expected: str = "") -> MiaoView:
        summary = await asyncio.to_thread(fetch, key, expected)
        uid = summary["uid"]
        self.save(owner, summary)
        now = time.monotonic()
        self.keys = {k: v for k, v in self.keys.items() if v[0] > now}
        self.keys[owner, uid] = (now + 86400, key)
        return view(summary)

    def save(
        self, owner: str, summary: dict, *, existing_only_if_absent: bool = False
    ) -> int:
        """Persist an encrypted monthly summary, preserving newer data during migration."""
        uid = summary["uid"]
        encrypted = self.vault.cipher().encrypt(json.dumps(summary).encode())
        with self.vault.store.connection(True) as db:
            action = (
                "NOTHING"
                if existing_only_if_absent
                else "UPDATE SET report=excluded.report"
            )
            return db.execute(
                "INSERT INTO pay_reports VALUES(?,?,?) ON CONFLICT(owner,uid) DO "
                + action,
                (owner, uid, encrypted),
            ).rowcount

    def cached(self, owner: str, uid: str) -> MiaoView | None:
        with self.vault.store.connection() as db:
            row = db.execute(
                "SELECT report FROM pay_reports WHERE owner=? AND uid=?", (owner, uid)
            ).fetchone()
        return view(json.loads(self.vault.cipher().decrypt(row[0]))) if row else None

    def refresh_key(self, owner: str, uid: str) -> str:
        expiry, key = self.keys.get((owner, uid), (0, ""))
        if expiry <= time.monotonic():
            self.keys.pop((owner, uid), None)
            return ""
        return key
