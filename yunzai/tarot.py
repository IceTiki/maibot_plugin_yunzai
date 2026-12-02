"""月谕圣牌收藏和同群近三十天的互换匹配。"""

from __future__ import annotations

import json
import time

from .calendar import official_image
from .media import MiaoView
from .news import pictures
from .store import Store
from .transport import Target

PATTERN = r"(?:喵喵)?(?:月谕|月喻|越狱|幻想真境剧诗|幻想|幻境|剧诗)(?:圣牌|卡片|卡牌|塔罗牌|card|tarot)(?:收藏|收集|交换|互换|换牌)?"
TRADE = ("交换", "互换", "换牌")


def holdings(album: dict) -> tuple[dict, set]:
    extra, missing = {}, set()
    for item in album["list"]:
        name = item.get("name")
        if not name:
            continue
        count = int(item.get("unlock_num") or 0)
        if not item.get("is_unlock") or count == 0:
            missing.add(name)
        elif count > 1:
            extra[name] = {"name": name, "num": count - 1, "icon": item.get("icon", "")}
    return extra, missing


def match(store: Store, target: Target, uid: str, name: str, album: dict, trade: bool):
    now = int(time.time())
    with store.connection(True) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS tarot(account TEXT,grp TEXT,qq TEXT,
                   uid TEXT,name TEXT,updated INTEGER,album TEXT,PRIMARY KEY(account,grp,qq))"""
        )
        db.execute("DELETE FROM tarot WHERE updated < ?", (now - 30 * 86400,))
        db.execute(
            "INSERT OR REPLACE INTO tarot VALUES(?,?,?,?,?,?,?)",
            (
                target.account,
                target.group,
                target.user,
                uid,
                name[:12],
                now,
                json.dumps(album, ensure_ascii=False),
            ),
        )
        if not trade:
            return None
        rows = db.execute(
            """SELECT qq,uid,name,album FROM tarot
                          WHERE account=? AND grp=? AND qq!=? AND uid!=? ORDER BY rowid""",
            (target.account, target.group, target.user, uid),
        ).fetchall()
    extra, missing = holdings(album)
    if not missing:
        return "你的「月谕圣牌」已全部收集，无需交换。"
    if not extra:
        return "你当前没有可用于交换的重复「月谕圣牌」。"
    matches = []
    for qq, other_uid, other_name, raw in rows:
        their_extra, their_missing = holdings(json.loads(raw))
        give = [v for k, v in extra.items() if k in their_missing]
        receive = [v for k, v in their_extra.items() if k in missing]
        if give and receive:
            matches.append(
                {
                    "qq": qq,
                    "uid": other_uid,
                    "name": other_name,
                    "selfCanGive": give,
                    "otherCanGive": receive,
                    "score": len(give) + len(receive),
                }
            )
    if not matches:
        return "本群暂无可互相交换的「月谕圣牌」用户。\n提示：需要群友先查询过 #月谕圣牌，才会进入本群交换匹配范围。"
    return sorted(matches, key=lambda x: -x["score"])[:8]


async def report(store: Store, target: Target, client, uid: str, sender: str, cmd: str):
    trade = cmd.endswith(TRADE)
    if trade and not target.group:
        return "「月谕圣牌交换」仅支持在群聊中查询。"
    raw = await client.get_imaginarium_theater(int(uid), raw=True)
    album = raw.get("tarot_card_state")
    if not album or not isinstance(album.get("list"), list):
        return "暂未获得「月谕圣牌」收藏数据..."
    for item in album["list"]:
        if not official_image(item.get("icon", "")):
            item["icon"] = ""
    peers = (
        match(store, target, uid, sender or target.user, album, trade)
        if target.group
        else None
    )
    if isinstance(peers, str):
        return peers
    data = {"uid": uid, "tarot_card_state": album}
    if trade:
        data.update(groupId=target.group, matches=peers)
        icons = {
            v["icon"]
            for p in peers
            for k in ("selfCanGive", "otherCanGive")
            for v in p[k]
        }
    else:
        icons = {v["icon"] for v in album["list"] if v.get("is_unlock")}
    return MiaoView(
        "tarotTrade" if trade else "tarot",
        {
            "game": "gs",
            "data": data,
            "newsImages": await pictures(store.path.parent / "game-icons", icons),
        },
    )
