"""七圣召唤的牌组、角色牌和行动牌查询。"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from .media import MiaoView
from .news import pictures

PATTERN = (
    r"七圣(?:召唤)?查询(?:(?:牌|卡)组(?:列表)?\d{0,2}|(?:角色|行动)?卡?牌(?:列表)?)"
)


async def cards(client, params: dict, kind: str) -> dict:
    result = []
    offset = 0
    while True:
        data = await client.request_game_record(
            "gcg/cardList",
            game=client.default_game,
            params={
                **params,
                "offset": offset,
                "limit": 100,
                "need_stats": "true",
                "need_action": str(kind == "action").lower(),
                "need_avatar": str(kind == "avatar").lower(),
            },
        )
        page = data.get("card_list") or []
        result.extend(page)
        if len(page) < 100 or (data.get("total") and len(result) >= int(data["total"])):
            break
        if len(result) > 2000 or (
            offset and result[offset - 1].get("id") == page[-1].get("id")
        ):
            raise ValueError("七圣卡牌分页异常，请稍后重试")
        offset += len(page)
    return {"card_list": result}


async def report(client, uid: str, cmd: str, folder: Path) -> MiaoView | str:
    from genshin import utility

    params = {"role_id": int(uid), "server": utility.recognize_genshin_server(int(uid))}
    values = {"uid": uid}
    if "组" in cmd:
        raw = await client.request_game_record(
            "gcg/deckList", game=client.default_game, params=params
        )
        decks = raw.get("deck_list") or []
        number = re.search(r"\d+$", cmd)
        if number:
            deck = next((d for d in decks if str(d.get("id")) == number[0]), None)
            if not deck:
                return f"无牌组{number[0]}，请查看#七圣查询卡组列表"
            values["Data"] = deck
            rows = [*deck.get("avatar_cards", []), *deck.get("action_cards", [])]
            mode = "deck"
        else:
            if not decks:
                return "暂无七圣召唤牌组"
            values["Data"] = decks
            rows = [card for deck in decks for card in deck.get("avatar_cards", [])]
            mode = "deckList"
        values.update(nickname=raw.get("nickname", ""), level=raw.get("level", 0))
    else:
        types = (
            ["avatar"]
            if "角色" in cmd
            else ["action"] if "行动" in cmd else ["avatar", "action"]
        )
        base, *lists = await asyncio.gather(
            client.request_game_record(
                "gcg/basicInfo", game=client.default_game, params=params
            ),
            *(cards(client, params, kind) for kind in types),
        )
        values["basicInfo"] = base
        for kind, page in zip(types, lists):
            values[kind + "_cardList"] = page
        rows = [
            row for page in lists for row in page["card_list"] if row.get("num", 0) > 0
        ]
        mode = "deckCard"
    return MiaoView(
        mode,
        {
            "game": "gs",
            "data": values,
            "newsImages": await pictures(
                folder, {row.get("image", "") for row in rows}
            ),
        },
    )
