"""Fetch official game announcements and cache the artwork used in event calendars."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
from http.client import HTTPException
from threading import Lock
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image

from .media import MiaoView,ROOT

SOURCES=json.loads((ROOT/"engine/calendar/sources.json").read_text(encoding="utf8"))
DOMAINS=("mihoyo.com","miyoushe.com","hoyoverse.com","hoyolab.com","mihoyo.com.cn","hoyoverse.com.cn","hoyocdn.com")
_EXTRA_TIMES_LOCK = Lock()
CALENDAR_PATTERN = r"^(?:(?:#|喵喵)+|#(?:星铁)+|#(?:绝区零)+)日历(?:列表)?$"


def calendar_command(text: str) -> tuple[str, str] | None:
    """Read the three calendar registrations from the pinned wiki app."""
    if not re.fullmatch(CALENDAR_PATTERN, text):
        return None
    game = (
        "sr"
        if text.startswith("#星铁")
        else "zzz" if text.startswith("#绝区零") else "gs"
    )
    return game, "日历列表" if text.endswith("列表") else "日历"


class OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not official_image(newurl):
            raise ValueError("公告服务返回了无效的资源地址")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def read_public(url: str, limit: int, *, timeout: float = 12) -> bytes:
    """Read a bounded response from an official public game endpoint."""
    with build_opener(OfficialRedirect()).open(
        Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.miyoushe.com/",
            },
        ),
        timeout=timeout,
    ) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("公告资源超出大小限制")
    return data


def cached_json(url: str, path: Path) -> dict:
    if path.exists() and time.time()-path.stat().st_mtime<600:
        return json.loads(path.read_bytes())
    try:
        raw=read_public(url,12*1024*1024)
        data=json.loads(raw)
        if data.get("retcode")!=0 or not isinstance(data.get("data"),dict):
            raise ValueError("游戏公告服务暂时不可用")
        replace(path,raw)
        return data
    except (OSError,ValueError):
        if path.is_file() and time.time()-path.stat().st_mtime<86400:
            return json.loads(path.read_bytes())
        raise


def replace(path: Path,raw: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(raw)
            f.close()
            os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)


def genshin_extra_times(folder: Path) -> dict:
    """Read Miao's optional public corrections without delaying retries on an outage."""
    with _EXTRA_TIMES_LOCK:
        path = folder / "gs-extra-times.json"
        now = time.time()
        try:
            saved = json.loads(path.read_bytes())
            times = saved["times"] if now < saved["expires"] else {}
            if now < saved["retry"]:
                return times
            expires = saved["expires"]
        except (OSError, ValueError, KeyError, TypeError):
            times, expires = {}, 0
        try:
            payload = json.loads(
                read_public("http://miao.games/api/calendar", 512 * 1024, timeout=2)
            )
            if (
                not isinstance(payload, dict)
                or payload.get("status") != 0
                or not isinstance(payload.get("data"), dict)
            ):
                raise ValueError("活动时间补充表不可用")
            times = {
                key: {"start": row["start"], "end": row["end"]}
                for key, row in payload["data"].items()
                if re.fullmatch(r"[0-9]+", key)
                and isinstance(row, dict)
                and all(
                    isinstance(row.get(field), str) and len(row[field]) <= 32
                    for field in ("start", "end")
                )
            }
            expires = now + 86400
        except (OSError, HTTPException, ValueError):
            pass
        try:
            replace(
                path,
                json.dumps(
                    {"times": times, "expires": expires, "retry": now + 600}
                ).encode(),
            )
        except OSError:
            pass  # The official calendar can still be rendered with a read-only cache.
        return times


def official_image(url: str) -> bool:
    if not isinstance(url,str): return False
    parsed=urlsplit(url)
    host=parsed.hostname or ""
    return parsed.scheme=="https" and not parsed.username and any(host==s or host.endswith("."+s) for s in DOMAINS)


def artwork(url: str,folder: Path) -> str | None:
    path=folder/(hashlib.sha256(url.encode()).hexdigest()+".img")
    if not path.is_file():
        try:
            from io import BytesIO
            raw=read_public(url,8*1024*1024)
            with Image.open(BytesIO(raw)) as image:
                image.verify()
            replace(path,raw)
        except (OSError,ValueError):
            return None
    return str(path)


async def calendar(service: Any,game: str,listed: bool) -> MiaoView:
    folder=service.store.path.parent/"calendar-cache"
    folder.mkdir(exist_ok=True)
    urls=SOURCES[game]
    requests = {
        key: asyncio.to_thread(cached_json, url, folder / f"{game}-{key}.json")
        for key, url in urls.items()
    }
    if game == "gs":
        requests["extraTimes"] = asyncio.to_thread(genshin_extra_times, folder)
    payload = dict(zip(requests, await asyncio.gather(*requests.values())))
    data=await service.calc("calendarData",game=game,payload=payload)
    data["displayMode"]="list" if listed else "calendar"
    candidates=set()
    def find(item):
        if isinstance(item,list):
            for row in item:find(row)
        if isinstance(item,dict):
            for key,value in item.items():
                if key in {"banner","icon"} and isinstance(value,str) and official_image(value):
                    candidates.add(value)
                else:
                    find(value)
    find(data.get("list",[]))
    limit=asyncio.Semaphore(6)
    async def fetch(url):
        async with limit:
            return url,await asyncio.to_thread(artwork,url,folder)
    images={url:path for url,path in await asyncio.gather(*(fetch(url) for url in candidates)) if path}
    return MiaoView("calendar",{"game":game,"data":data,"calendarImages":images})
