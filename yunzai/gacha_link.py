"""Retrieve wish history from the official game service for a private link."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from .store import LIMIT, UID, Store

SETTING = r"设置全量(?:更新|获取)(?:抽卡|祈愿)记录\s*(?:开|关|on|off)?"
POOLS = {"gs": (301, 302, 500, 200), "sr": (11, 12, 21, 22, 1, 2)}
POOL_NAMES = {
    "gs": ("角色", "武器", "集录", "常驻"),
    "sr": ("角色", "光锥", "角色联动", "光锥联动", "常驻", "新手"),
}
REGIONS = {
    "gs": {"cn_gf01", "cn_qd01", "os_usa", "os_euro", "os_asia", "os_cht"},
    "sr": {
        "prod_gf_cn",
        "prod_qd_cn",
        "prod_official_usa",
        "prod_official_euro",
        "prod_official_asia",
        "prod_official_cht",
    },
}


@dataclass(frozen=True)
class WishLink:
    game: str
    overseas: bool
    key: str = field(repr=False)
    region: str = ""


def official_url(text: str):
    """Extract the authorization parameter without following the supplied URL."""
    m = re.search(r"https://[^\s<>]+", text)
    if not m or len(m[0]) > 18000:
        raise ValueError("请私聊发送游戏内的完整抽卡记录链接")
    url = urlsplit(m[0].replace("&amp;", "&").replace("〈=", "&lang="))
    host = url.hostname or ""
    if (
        url.username
        or url.password
        or not any(
            host == domain or host.endswith("." + domain)
            for domain in ("mihoyo.com", "hoyoverse.com", "hoyolab.com")
        )
    ):
        raise ValueError("请使用游戏官方的抽卡记录链接")
    return url


def parse_link(text: str) -> WishLink:
    from .payments import is_customer

    url = official_url(text)
    host = url.hostname or ""
    if is_customer(url):
        raise ValueError("充值查询请使用原神客服链接")
    params = parse_qs(url.query)
    app = params.get("auth_appid", [""])[0]
    if app and app not in {
        "webview_gacha",
        "webview_gacha_hk4e",
        "webview_gacha_hkrpg",
    }:
        raise ValueError("请使用游戏内的抽卡记录链接")
    key = params.get("authkey", [""])[0]
    if not key or len(key) > 16000:
        raise ValueError("链接缺少有效的抽卡授权")
    context = " ".join(
        [
            host,
            url.path,
            params.get("game_biz", [""])[0],
            params.get("region", [""])[0],
            params.get("auth_appid", [""])[0],
        ]
    ).lower()
    if "nap_" in context or "zzz" in context:
        raise ValueError("当前记录格式支持原神和星铁")
    region = params.get("region", [""])[0].lower()
    game = (
        "sr"
        if re.search(r"hkrpg|prod_(?:gf_|qd_|official)|sr[_-]event", context)
        else "gs"
    )
    overseas = (
        host.endswith(("hoyoverse.com", "hoyolab.com"))
        or "_global" in context
        or "prod_official" in context
    )
    if region in REGIONS[game]:
        overseas = region.startswith(("os_", "prod_official_"))
    else:
        region = ""
    return WishLink(game, overseas, key, region)


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_page(link: WishLink, pool: int, cursor: str, *, page: int = 1) -> list[dict]:
    """Choose a fixed official service URL independently of the link hostname."""
    game = "hk4e" if link.game == "gs" else "hkrpg"
    domain = "-sg.hoyoverse.com" if link.overseas else ".mihoyo.com"
    path = "gacha_info/api" if link.game == "gs" else "common/gacha_record/api"
    method = "getLdGachaLog" if pool in {21, 22} else "getGachaLog"
    default_region = {
        "gs": ("cn_gf01", "os_usa"),
        "sr": ("prod_gf_cn", "prod_official_usa"),
    }
    region = link.region or default_region[link.game][link.overseas]
    query = urlencode(
        {
            "authkey": link.key,
            "authkey_ver": 1,
            "lang": "zh-cn",
            "game_biz": game + ("_global" if link.overseas else "_cn"),
            "gacha_type": pool,
            "real_gacha_type": pool,
            "size": 20,
            "page": page,
            "region": region,
            "end_id": cursor,
        }
    )
    url = f"https://public-operation-{game}{domain}/{path}/{method}?{query}"
    try:
        with build_opener(DirectOnly()).open(url, timeout=15) as resp:
            packet = json.loads(resp.read(512 * 1024))
    except Exception:
        raise ValueError("抽卡服务暂时无法访问，请稍后重试") from None
    if not isinstance(packet, dict):
        raise ValueError("抽卡服务暂时无法访问，请稍后重试")
    if packet.get("retcode") != 0:
        raise ValueError("抽卡链接已失效或游戏不匹配，请重新复制链接")
    data = packet.get("data")
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("抽卡接口记录格式异常，请稍后重试")
    return rows


async def sync_records(
    store: Store,
    owner: str,
    link: WishLink,
    full: bool,
    *,
    on_start: Callable[[], Awaitable[None]] | None = None,
) -> tuple[str, str]:
    """Page each banner, then commit the complete validated update together."""
    rows, uid, known = [], "", {}
    total_bytes = 0
    protected = set()
    summaries = []
    for pool, name in zip(POOLS[link.game], POOL_NAMES[link.game], strict=True):
        cursor, number = "0", 1
        count = 0
        available = False
        while True:
            page = await asyncio.to_thread(read_page, link, pool, cursor, page=number)
            if not page:
                break
            available = True
            if not uid:
                uid = str(page[0].get("uid", ""))
                if not UID.fullmatch(uid):
                    raise ValueError("抽卡接口未返回有效 UID")
                with store.connection() as db:
                    for kind, record_id in db.execute(
                        "SELECT pool,id FROM pulls WHERE owner=? AND game=? AND uid=?",
                        (owner, link.game, uid),
                    ):
                        if link.game == "gs" and str(kind) == "100":
                            protected.add(record_id)
                        if not full:
                            known.setdefault(str(kind), set()).add(record_id)
                if any(str(row.get("uid")) != uid for row in page):
                    raise ValueError("抽卡接口返回的 UID 不一致")
                if on_start is not None:
                    await on_start()
            elif any(str(row.get("uid")) != uid for row in page):
                raise ValueError("抽卡接口返回的 UID 不一致")
            total_bytes += len(json.dumps(page, ensure_ascii=False).encode())
            if total_bytes > LIMIT:
                raise ValueError("记录过多，请使用 JSON 文件导入")
            for index, row in enumerate(page):
                if str(row.get("id")) in known.get(str(pool), ()):
                    break
            else:
                index = len(page)
            rows.extend(page[:index])
            count += index
            if index < len(page):
                break
            last = str(page[-1].get("id", ""))
            if not re.fullmatch(r"[0-9]{1,32}", last) or (
                cursor != "0" and int(last) >= int(cursor)
            ):
                raise ValueError("抽卡接口分页异常，请稍后重试")
            cursor = last
            number += 1
            await asyncio.sleep(0.5)
        if available:
            summaries.append(f"[{name}]记录获取成功，更新{count}条")
    if not uid:
        return "", "官方查询期内暂无抽卡记录"
    count, added = 0, 0
    before = len(rows)
    rows = [row for row in rows if str(row.get("id")) not in protected]
    if len(rows) < before:
        summaries.append(f"保留 {before - len(rows)} 条与旧池 ID 冲突的本地记录。")
    if rows:
        data = json.dumps(
            {"info": {"uid": uid}, "list": rows}, ensure_ascii=False
        ).encode()
        count, inserted = store.import_records(owner, link.game, data, refresh=full)
        added = sum(inserted.values())
    prefix = "*" if link.game == "sr" else "#"
    weapon = "光锥" if link.game == "sr" else "武器"
    summary = (
        f"UID {uid} 抽卡记录更新完成，读取 {count} 条，新增 {added} 条。\n"
        f"【{prefix}全部记录】统计全部抽卡数据\n"
        f"【{prefix}{weapon}记录】统计{weapon}池数据\n"
        f"【{prefix}角色统计】按卡池统计数据\n"
        f"【{prefix}导出记录】导出记录数据"
    )
    return uid, "\n".join([*summaries, summary])


async def sync(store: Store, owner: str, link: WishLink, full: bool) -> str:
    """Return the user-facing summary of a complete import."""
    _, summary = await sync_records(store, owner, link, full)
    return summary
