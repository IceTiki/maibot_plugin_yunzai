"""Account-aware Genshin and Star Rail character and equipment material estimates."""

from __future__ import annotations

import asyncio
import re

from .calendar import official_image
from .media import MiaoView
from .news import pictures

PATTERN = r"(?:角色(?:养成计算|养成|计算)|[^#*/%,，\s]{1,32}?(?:养成|计算)[0-9,， ]*)"
LIMITS = {"gs": (90, 90, 10, 10, 10), "sr": (80, 80, 6, 10, 10, 10)}
CALCULATOR_API = "https://api-takumi.mihoyo.com/event/e20200928calculate/"
CALCULATOR_REFERER = (
    "https://webstatic.mihoyo.com/ys/event/e20200923adopt_calculator/index.html"
)
GROWTH_FAILURE = "米游社计算器请求失败，未扣除背包材料"


def help_text(game: str) -> str:
    example = "*克拉拉养成75 80 6 9 9 9" if game == "sr" else "#刻晴养成81 90 9 9 9"
    return (
        "角色养成计算\n示例：" + example + "\n参数依次为角色、武器和各项技能的目标等级"
    )


async def report(service, target, game: str, cmd: str):
    from genshin import utility

    if game not in LIMITS:
        return None
    if cmd in {"角色养成", "角色养成计算", "角色计算"}:
        return help_text(game)
    parts = re.fullmatch(r"(.+?)(?:养成|计算)([0-9,， ]*)", cmd)
    if not parts:
        return None
    name = service.store.alias("account:" + target.account, game, parts[1])
    char = await service.calc("lookup", name=name, game=game)
    if not char:
        return None
    role_id = int(char["id"])
    if role_id in {10000005, 10000007, 20000000}:
        return "暂不支持旅行者养成计算"
    targets = list(LIMITS[game])
    levels = [int(s) for s in re.findall(r"\d+", parts[2])]
    if len(levels) > len(targets) or any(n < 1 for n in levels):
        return "设置角色、武器、技能等级有误\n" + help_text(game)
    for i, n in enumerate(levels):
        targets[i] = min(n, targets[i])
    uid = service.required_uid(target, game)
    client = service.vault.client(target.owner, game, uid)
    if game == "gs":
        region = utility.recognize_genshin_server(int(uid))
        params = {"role_id": uid, "server": region}
        raw = await client.request_game_record(
            "character/list", game=client.default_game, method="POST", data=params
        )
        player = next(
            (row for row in raw.get("list", []) if int(row["id"]) == role_id), None
        )
        if player:
            detail = await client.request_calculator(
                "sync/avatar/detail",
                method="GET",
                params={"uid": uid, "region": region, "avatar_id": role_id},
            )
            skills = detail.get("skill_list", [])
        else:
            detail = await client.request_calculator(
                "avatarSkill/list", method="GET", params={"avatar_id": role_id}
            )
            skills = [{**v, "level_current": 1} for v in detail.get("list", [])]
            player = {"level": 1, "name": char["name"], "rarity": char["star"]}
        skills = [s for s in skills if s.get("max_level") != 1]
        if len(skills) < 3:
            return "暂无角色技能数据，请稍后再试"
        item = {
            "avatar_id": role_id,
            "avatar_level_current": player["level"],
            "avatar_level_target": targets[0],
            "skill_list": [
                {
                    "id": v["group_id"],
                    "level_current": v.get("level_current", 1),
                    "level_target": t,
                }
                for v, t in zip(skills[:3], targets[2:])
            ],
        }
        if w := player.get("weapon"):
            if int(w["rarity"]) < 3:
                targets[1] = 70
            item["weapon"] = {
                "id": w["id"],
                "level_current": w["level"],
                "level_target": targets[1],
            }
        result = await client.request_calculator(
            "batch_compute", api_version=3, data={"items": [item]}
        )
        values = result["overall_material_consume"]
        costs = {
            key: [
                dict(row)
                for group in values.get(key) or []
                for row in group.get("consume") or []
            ]
            for key in ("avatar_consume", "avatar_skill_consume", "weapon_consume")
        }
    else:
        region = utility.recognize_starrail_server(int(uid))
        params = {"role_id": uid, "server": region, "need_wiki": "true"}
        raw = await client.request_game_record(
            "avatar/info", game=client.default_game, params=params
        )
        player = next(
            (row for row in raw.get("avatar_list", []) if int(row["id"]) == role_id),
            None,
        )
        base = (
            "https://api-takumi.mihoyo.com/"
            if client.region.value == "cn"
            else "https://sg-public-api.hoyolab.com/"
        )
        detail = await client.request(
            base + "event/rpgcalc/avatar/detail",
            method="GET",
            params={
                "game": "hkrpg",
                "lang": "zh-cn",
                "item_id": role_id,
                "tab_from": "TabOwned" if player else "TabAll",
                "change_target_level": 0,
                "uid": uid,
                "region": region,
            },
        )
        player = player or {"name": char["name"], "level": 1, "rarity": char["star"]}
        skills = detail.get("skills", [])
        if not skills:
            return "暂无角色技能数据，请稍后再试"
        skill_targets = [
            {
                "item_id": v["point_id"],
                "cur_level": v["cur_level"],
                "target_level": targets[2 + i] if i < 4 else v["target_level"],
            }
            for i, v in enumerate(skills)
        ]
        order = {
            "game": "hkrpg",
            "avatar": {
                "item_id": role_id,
                "cur_level": player["level"],
                "target_level": targets[0],
            },
            "skill_list": skill_targets,
        }
        if w := player.get("equip"):
            order["equipment"] = {
                "item_id": w["id"],
                "cur_level": w["level"],
                "target_level": targets[1],
            }
        result = await client.request(
            base + "event/rpgcalc/compute",
            method="POST",
            params={"game": "hkrpg"},
            data=order,
        )
        costs = {
            key: [dict(row) for row in result.get(key) or []]
            for key in ("avatar_consume", "skill_consume", "equipment_consume")
        }
        skills = [v for v in skills if v.get("max_level") != 1]
    refs = set()
    for group in [
        skills,
        [player.get("weapon") or player.get("equip") or {}],
        *costs.values(),
    ]:
        for row in group:
            image = row.get("icon") or row.get("item_url") or ""
            if official_image(image):
                refs.add(image)
    for group in costs.values():
        for row in group:
            count = int(row.get("num") or 0)
            if count > 10000:
                row["num"] = f"{count/10000:.1f} w"
            row["isTalent"] = "「" in (row.get("name") or row.get("item_name") or "")
    return MiaoView(
        "growGS" if game == "gs" else "growSR",
        {
            "game": game,
            "data": {
                "uid": uid,
                "dataCharacter": {**player, "name": char["name"]},
                "setSkill": targets,
                "skillList": skills,
                "computes": costs,
            },
            "newsImages": await pictures(
                service.store.path.parent / "game-icons", refs
            ),
        },
    )


def growth_api_level(stage: dict) -> int:
    """Encode ascension at a level boundary using the calculator's next level."""
    level = stage["level"]
    promote = sum(level > threshold for threshold in (20, 40, 50, 60, 70, 80))
    return min(level + int(stage["promote"] > promote), 90)


async def growth_inventory_request(client, uid: str, region: str, growth: dict) -> dict:
    """Request inventory-adjusted costs for the local character or weapon plan."""
    options = {"headers": {"Referer": CALCULATOR_REFERER}, "allow_redirects": False}
    current = growth["curr"]
    target = growth["to"]
    if growth.get("isWeapon"):
        item = {
            "weapon": {
                "id": growth["itemId"],
                "level_current": growth_api_level(current),
                "level_target": growth_api_level(target),
            }
        }
    else:
        item = {
            "avatar_id": growth["itemId"],
            "avatar_level_current": growth_api_level(current),
            "avatar_level_target": growth_api_level(target),
        }
        changes = [key for key in "aeq" if target[key] > current[key]]
        if changes:
            result = await client.request(
                CALCULATOR_API + "v1/avatarSkill/list",
                method="GET",
                params={"avatar_id": growth["itemId"], "lang": "zh-cn"},
                **options,
            )
            skills = [row for row in result["list"] if int(row["max_level"]) != 1]
            if len(skills) < 3:
                raise ValueError("角色技能数据不全")
            item["skill_list"] = [
                {
                    "id": int(skills["aeq".index(key)]["group_id"]),
                    "level_current": current[key],
                    "level_target": target[key],
                }
                for key in changes
            ]
    return await client.request(
        CALCULATOR_API + "v3/batch_compute",
        method="POST",
        data={"items": [item], "uid": uid, "region": region, "lang": "zh-cn"},
        **options,
    )


async def profile_growth_view(service, target, uid: str, growth: dict) -> MiaoView:
    """Add inventory results only for the requesting sender's exact authorized UID."""
    view = MiaoView("grow", {"data": growth})
    if not uid or (target.data_user and target.data_user != target.user):
        return view
    if uid not in service.vault.uids(target.owner, "gs"):
        return view
    notices = growth["notice"]
    prefix = uid[:-8]
    if prefix in {"6", "7", "8", "9", "18"}:
        notices.insert(0, "国际服暂不支持扣除背包材料")
        return view
    try:
        client = service.vault.client(target.owner, "gs", uid)
        if client.region.value != "cn":
            notices.insert(0, "国际服暂不支持扣除背包材料")
            return view
        region = "cn_qd01" if prefix == "5" else "cn_gf01"
        async with asyncio.timeout(12):
            result = await growth_inventory_request(client, uid, region, growth)
        consume = result.get("overall_consume")
        if not isinstance(consume, list):
            raise ValueError("米游社计算器未返回材料数据")
        if not result.get("has_user_info"):
            notices.insert(0, "米游社计算器未返回背包数据，未扣除背包材料")
            return view
        lack = await service.calc("growInventory", consume=consume)
        unknown_icons = []
        for item in lack["items"]:
            url = item.pop("fallbackIcon")
            if not item["icon"] and official_image(url):
                unknown_icons.append((item, url))
        images = (
            await pictures(
                service.store.path.parent / "game-icons",
                {url for _, url in unknown_icons},
            )
            if unknown_icons
            else {}
        )
        for item, url in unknown_icons:
            if url in images:
                item["icon"] = url
    except Exception:
        notices.insert(0, GROWTH_FAILURE)
        return view

    if images:
        view.values["newsImages"] = images
    growth["lack"] = {"uid": uid, **lack}
    if growth.get("uid") == uid:
        growth["moraTotal"] = lack["mora"]
        growth["moraLack"] = True
    notices.insert(
        0,
        f"已通过米游社计算器扣除UID:{uid}背包内材料（含可合成材料），背包数据可能存在延迟",
    )
    return view
