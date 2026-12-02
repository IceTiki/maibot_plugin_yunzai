"""Fetch and cache QQ avatars for leaderboards and player cards."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from PIL import Image

from .calendar import replace
from .store import Store, UID


FACE_URL = "https://q.qlogo.cn/g?b=qq&s=0&nk="
QQ_ID = re.compile(r"[1-9][0-9]{0,19}")
MAX_BYTES = 512 * 1024
MAX_PIXELS = 1024 * 1024
MAX_DOWNLOADS = 12
CACHE_TTL = 24 * 60 * 60
TOTAL_WAIT = 3.0
NETWORK_SLOTS = BoundedSemaphore(4)
FORMATS = ("PNG", "JPEG", "WEBP", "GIF")


class QlogoRedirect(HTTPRedirectHandler):
    """Follow only bounded redirects to QQ's official avatar domain."""

    max_redirections = 3
    max_repeats = 1

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        remaining = self.deadline - time.monotonic()
        try:
            parsed = urlsplit(newurl)
            host = parsed.hostname or ""
            permitted = (
                parsed.scheme == "https"
                and (host == "qlogo.cn" or host.endswith(".qlogo.cn"))
                and parsed.username is None
                and parsed.password is None
                and parsed.port in (None, 443)
            )
        except ValueError:
            return None
        if not permitted or remaining <= 0:
            return None
        req.timeout = max(0.01, remaining)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _valid_cache(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return False
        with Image.open(path, formats=("PNG",)) as image:
            if image.width > 160 or image.height > 160:
                return False
            image.verify()
            return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def _fresh_cache(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < CACHE_TTL
    except OSError:
        return False


def _sources(
    store: Store, account: str, uids: list[str]
) -> tuple[dict[str, str], dict[str, Path], dict[str, Path]]:
    folder = store.path.parent / "rank-faces"
    if folder.is_symlink():
        return {}, {}, {}
    folder.mkdir(exist_ok=True)
    with store.connection() as db:
        owners = dict(
            db.execute(
                """SELECT uid,qq FROM rank_uid_owners WHERE account=?
                   AND (expires IS NULL OR expires>?)
                   AND uid IN (SELECT value FROM json_each(?))""",
                (account, int(time.time()), json.dumps(uids)),
            )
        )
    urls: dict[str, str] = {}
    cached: dict[str, Path] = {}
    missing: dict[str, Path] = {}
    for uid in uids:
        qq = owners.get(uid)
        if not isinstance(qq, str) or not QQ_ID.fullmatch(qq):
            continue
        url = urls[uid] = FACE_URL + qq
        if url not in cached and url not in missing:
            key = hashlib.sha256(url.encode("ascii")).hexdigest()
            path = folder.resolve() / f"{key}.png"
            if _valid_cache(path):
                cached[url] = path
            if url not in cached or not _fresh_cache(path):
                missing[url] = path
    return urls, cached, missing


def _download(url: str, deadline: float) -> bytes:
    with build_opener(ProxyHandler({}), QlogoRedirect(deadline)).open(
        Request(url, headers={"Accept": "image/*"}),
        timeout=max(0.01, deadline - time.monotonic()),
    ) as response:
        data = bytearray()
        while time.monotonic() < deadline and len(data) <= MAX_BYTES:
            chunk = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
        raise ValueError("QQ 头像响应超限")


def _cache_thumbnail(url: str, path: Path, deadline: float) -> str | None:
    if not NETWORK_SLOTS.acquire(timeout=max(0, deadline - time.monotonic())):
        return None
    try:
        if _fresh_cache(path) and _valid_cache(path):
            return str(path)
        if time.monotonic() >= deadline:
            return None
        raw = _download(url, deadline)
        if len(raw) > MAX_BYTES:
            return None
        with Image.open(BytesIO(raw), formats=FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            preview = image.convert("RGBA")
            preview.thumbnail((160, 160))
            encoded = BytesIO()
            preview.save(encoded, format="PNG")
        replace(path, encoded.getvalue())
        return str(path)
    except HTTPError as error:
        error.close()
        return None
    except (
        OSError,
        ValueError,
        SyntaxError,
        HTTPException,
        Image.DecompressionBombError,
    ):
        return None
    finally:
        NETWORK_SLOTS.release()


def sender_face(store: Store, user: str) -> dict[str, str]:
    """Resolve the sender's public QQ avatar using the shared thumbnail cache."""
    if not QQ_ID.fullmatch(user):
        return {}
    folder = store.path.parent / "rank-faces"
    if folder.is_symlink():
        return {}
    url = FACE_URL + user
    path = folder / (hashlib.sha256(url.encode("ascii")).hexdigest() + ".png")
    try:
        folder.mkdir(exist_ok=True)
        face = _cache_thumbnail(url, path, time.monotonic() + TOTAL_WAIT)
    except OSError:
        face = None
    return {url: str(path)} if face or _valid_cache(path) else {}


async def prepare_rank_faces(
    store: Store, account: str, members: list[dict]
) -> dict[str, str]:
    """Attach only locally available avatar paths before rendering an account's board."""
    uids = {}
    for row in members:
        row.pop("qqFace", None)
        uid = str(row.get("uid", ""))
        if UID.fullmatch(uid):
            uids[uid] = None
    if not uids:
        return {}
    deadline = time.monotonic() + TOTAL_WAIT
    try:
        urls, cached, missing = await asyncio.wait_for(
            asyncio.to_thread(_sources, store, account, list(uids)),
            timeout=TOTAL_WAIT,
        )
    except (TimeoutError, OSError, sqlite3.Error):
        return {}
    files = {url: str(path) for url, path in cached.items()}
    tasks = {
        asyncio.create_task(
            asyncio.to_thread(_cache_thumbnail, url, path, deadline)
        ): url
        for url, path in sorted(missing.items(), key=lambda item: item[0] in cached)[
            :MAX_DOWNLOADS
        ]
    }
    if tasks:
        try:
            finished, _ = await asyncio.wait(
                tasks, timeout=max(0, deadline - time.monotonic())
            )
            for task in finished:
                if not task.cancelled() and task.exception() is None:
                    if path := task.result():
                        files[tasks[task]] = path
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    for row in members:
        url = urls.get(str(row.get("uid", "")))
        if url in files:
            row["qqFace"] = url
    return files
