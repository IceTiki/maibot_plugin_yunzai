"""Resolve pinned MiHoYo forum emoticons inside sanitized article text."""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeGuard

from .calendar import official_image, read_public, replace

EMOTICON_SET = "https://bbs-api.miyoushe.com/misc/api/emoticon_set?gids="
MARKER = re.compile(r"_\(([^)]*)\)")
CATALOG_MAX_AGE = 24 * 60 * 60
MAX_IMAGES = 32


def _is_official(url: object) -> TypeGuard[str]:
    """Reject malformed URLs without interrupting the rest of the article."""
    if not isinstance(url, str):
        return False
    try:
        return official_image(url)
    except ValueError:
        return False


def _read_catalog(folder: Path, gid: int) -> dict:
    path = folder / f"emoticons-{gid}.json"
    try:
        saved = json.loads(path.read_bytes())
        if (
            isinstance(saved, dict)
            and time.time() - path.stat().st_mtime < CATALOG_MAX_AGE
        ):
            return saved
    except (OSError, ValueError):
        saved = {}
    try:
        packet = json.loads(
            read_public(EMOTICON_SET + str(gid), 8 * 1024 * 1024, timeout=4)
        )
        if not isinstance(packet, dict) or packet.get("retcode") != 0:
            raise ValueError("米游社表情服务暂时不可用")
        data = packet.get("data")
        sets = data.get("list") if isinstance(data, dict) else None
        if not isinstance(sets, list):
            raise ValueError("米游社表情列表格式异常")
        catalog = {}
        for group in sets:
            if not isinstance(group, dict) or not group.get("icon"):
                continue
            entries = group.get("list")
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                name, url = entry.get("name"), entry.get("icon")
                if isinstance(name, str) and name and _is_official(url):
                    catalog[name] = url
    except (OSError, ValueError):
        return saved if isinstance(saved, dict) else {}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        replace(path, json.dumps(catalog, ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass
    return catalog


async def article_emotes(
    markup: Sequence[str], gid: int, folder: Path
) -> dict[str, str]:
    """Find official image URLs only for markers in escaped text fragments."""
    names = dict.fromkeys(
        html.unescape(match[1])
        for part in markup
        if not part.startswith("<")
        for match in MARKER.finditer(part)
    )
    if not names:
        return {}
    catalog = await asyncio.to_thread(_read_catalog, folder, gid)
    matches = {}
    urls = set()
    for name in names:
        url = catalog.get(name)
        if not _is_official(url) or (url not in urls and len(urls) >= MAX_IMAGES):
            continue
        matches[name] = url
        urls.add(url)
    return matches


def render_emotes(
    markup: Sequence[str], emoticons: Mapping[str, str], images: Mapping[str, str]
) -> str:
    """Emit the original inline image class only for successfully cached images."""

    def replace_marker(match: re.Match[str]) -> str:
        name = html.unescape(match[1])
        url = emoticons.get(name)
        if not url or url not in images:
            return match[0]
        return (
            '<img class="emoticon-image" src="'
            + html.escape(url, quote=True)
            + '" alt="'
            + html.escape(html.unescape(match[0]), quote=True)
            + '">'
        )

    return "".join(
        part if part.startswith("<") else MARKER.sub(replace_marker, part)
        for part in markup
    )
