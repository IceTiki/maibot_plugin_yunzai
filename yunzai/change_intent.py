"""Recognize unambiguous profile changes before scheduling the full parser."""

from __future__ import annotations

import re

from .character_card import INDEX

_UID_LABEL = re.compile(r"uid\s*[:：]?\s*(?=[0-9]{9,10}(?![0-9]))")
_CHANGE = re.compile(
    r"#*(?:[0-9]{9,10})?(?P<role>.+?)"
    r"(?:详细|详情|面板|面版|圣遗物|遗器|伤害(?:[1-9][0-9]*)?)?"
    r"\s*(?:[0-9]{9,10})?换(?P<modifier>.+)"
)
_IMPLICIT_UID = re.compile(r"[0-9]{9,10}")
_UNSAFE_SPACE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]")
_TRAVELER_NAME = re.compile(r"旅行者|主角?|空|荧|爷")
_CONSTELLATION = re.compile(r"[0-6零一二三四五六满](?:命|魂|星魂)")
_REFINEMENT = re.compile(
    r"(?:[1-5一二三四五满](?:精炼?|叠影?)|(?:精炼?|叠影?)[1-5一二三四五])\s*武器"
)
_LEVEL = r"(?:1[0-5]|[1-9])"
_TALENTS = {
    game: re.compile(rf"(?:天赋|技能|行迹)(?:{_LEVEL}[ ,]?){{{count - 1}}}{_LEVEL}")
    for game, count in (("gs", 3), ("sr", 4))
}


def quick_change_intent(
    game: str, cmd: str, aliases: dict[str, dict[str, str]] | None = None
) -> bool:
    """Return True only for a proven subset of the fixed JS change grammar."""
    if game not in _TALENTS or "换" not in cmd or _UNSAFE_SPACE.search(cmd):
        return False
    # Keep the same prefix and optional UID grammar as Game.parse_profile_change.
    text = ("星铁" if game == "sr" else "") + cmd
    preferred = "sr" if "星铁" in text else "gs"
    normalized = _UID_LABEL.sub("", text.lower()).replace("星铁", "", 1)
    match = _CHANGE.fullmatch(normalized)
    if not match:
        return False
    name = _IMPLICIT_UID.sub("", match["role"].strip())
    resolved_game = ""
    key = name.strip().lower()
    if (
        preferred == "gs"
        and _TRAVELER_NAME.search(key)
        and key not in INDEX["gs"]["aliases"]
    ):
        # The fixed model checks Traveler elements before consulting aliases.
        return False
    for candidate in (preferred, "sr" if preferred == "gs" else "gs"):
        index = INDEX[candidate]
        if key in index["chars"]:
            resolved_game = candidate
            break
        custom = (aliases or {}).get(candidate, {})
        if key in custom:
            canonical = custom[key]
            if not isinstance(canonical, str):
                return False
            char_id = index["aliases"].get(canonical.strip().lower())
            if not char_id or (candidate == "gs" and _TRAVELER_NAME.search(canonical)):
                return False
            resolved_game = candidate
            break
        if key in index["aliases"]:
            resolved_game = candidate
            break
    if not resolved_game:
        return False
    modifier = match["modifier"].strip()
    return bool(
        _CONSTELLATION.fullmatch(modifier)
        or _REFINEMENT.fullmatch(modifier)
        or _TALENTS[resolved_game].fullmatch(modifier)
        or (resolved_game == "sr" and modifier == "满行迹")
    )
