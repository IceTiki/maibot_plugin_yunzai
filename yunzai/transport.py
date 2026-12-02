"""QQ message segments, bounded JSON attachments and session addressing."""

from __future__ import annotations

import base64
import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from .record_file_link import read_file_link
from .store import LIMIT


@dataclass(frozen=True)
class ForwardText:
    summary: str
    messages: tuple[str, ...]


async def send_forward(
    ctx: Any, target: Target, nodes: list[dict], summary: str
) -> None:
    """Send a merged message through the native SnowLuma action."""
    from .chat_tools import API

    action = "group" if target.group else "private"
    recipient = {"group_id": target.group} if target.group else {"user_id": target.user}
    reply = await ctx.api.call(
        API + f"message.send_{action}_forward_msg",
        params={**recipient, "messages": nodes, "summary": summary},
    )
    if not isinstance(reply, dict) or reply.get("retcode") != 0:
        raise RuntimeError("QQ 合并转发投递失败")


@dataclass(frozen=True)
class Target:
    platform: str
    account: str
    user: str
    group: str
    stream: str
    scope: str
    data_user: str = ""

    @property
    def owner(self) -> str:
        return json.dumps(
            [self.platform, self.account, self.data_user or self.user],
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @property
    def conversation(self) -> tuple[str, str, str]:
        return self.owner, self.scope, self.group

    @classmethod
    def read(cls, kwargs: dict) -> Target:
        msg = kwargs.get("message") or {}
        info = msg.get("message_info") or msg
        user = info.get("user_info") or {}
        group = info.get("group_info") or {}
        extra = info.get("additional_config") or msg.get("additional_config") or {}
        return cls(
            str(
                kwargs.get("platform")
                or msg.get("platform")
                or info.get("platform")
                or user.get("platform")
                or ""
            ),
            str(
                msg.get("account_id")
                or info.get("account_id")
                or extra.get("account_id")
                or extra.get("platform_io_account_id")
                or ""
            ),
            str(kwargs.get("user_id") or user.get("user_id") or ""),
            str(kwargs.get("group_id") or group.get("group_id") or ""),
            str(
                kwargs.get("stream_id")
                or msg.get("session_id")
                or msg.get("stream_id")
                or ""
            ),
            str(msg.get("scope") or info.get("scope") or extra.get("scope") or ""),
        )

    async def session(self, ctx: Any) -> str:
        if self.stream:
            return self.stream
        args = {"group_id": self.group} if self.group else {"user_id": self.user}
        result = await ctx.chat.open_session(
            platform=self.platform,
            account_id=self.account,
            scope=self.scope,
            chat_type="group" if self.group else "private",
            **args,
        )
        return result.get("stream_id") or result["session_id"]


def segments(raw: Any):
    if isinstance(raw, list):
        for item in raw:
            yield from segments(item)
    elif isinstance(raw, dict):
        if raw.get("type") == "seglist":
            yield from segments(raw.get("data"))
        else:
            yield raw
    elif isinstance(raw, str):
        yield {"type": "text", "data": raw}


def reply_id(part: dict) -> str:
    """Read a nonzero OneBot message ID from a SnowLuma or MaiBot reply segment."""
    if part.get("type") != "reply":
        return ""
    data = part.get("data")
    if isinstance(data, dict):
        data = next(
            (
                data[key]
                for key in ("target_message_id", "message_id", "id")
                if data.get(key) not in (None, "")
            ),
            None,
        )
    if type(data) not in {int, str}:
        return ""
    value = str(data).strip()
    if re.fullmatch(r"[+-]?[0-9]+", value):
        digits = value.lstrip("+-").lstrip("0")
        if digits and value.startswith("-"):
            return "-" + digits
        return digits
    return value


class AttachmentTooLarge(ValueError):
    def __init__(self) -> None:
        super().__init__("附件过大")


def decode_attachment(response: dict, peer_cache: str, mounted_cache: str) -> bytes:
    if response.get("retcode", 0) != 0:
        raise ValueError("QQ 客户端未能读取附件，可重新发送")
    data = response.get("data", response)
    if not isinstance(data, dict):
        raise ValueError("附件响应无效")
    encoded = data.get("base64")
    if isinstance(encoded, str) and encoded:
        if len(encoded) > 4 * ((LIMIT + 2) // 3):
            raise AttachmentTooLarge()
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > LIMIT:
            raise AttachmentTooLarge()
        return raw
    path = data.get("file")
    if not peer_cache or not mounted_cache or not isinstance(path, str):
        raise ValueError("QQ 返回了本地文件路径，请服主配置只读附件缓存挂载")
    prefix = PurePosixPath(peer_cache)
    remote = PurePosixPath(path)
    if (
        not remote.is_absolute()
        or not prefix.is_absolute()
        or not remote.is_relative_to(prefix)
    ):
        raise ValueError("附件不在指定的缓存目录内")
    relative = remote.relative_to(prefix)
    if ".." in relative.parts or any(
        "\\" in part or ":" in part for part in relative.parts
    ):
        raise ValueError("附件路径无效")
    root = Path(mounted_cache).resolve(strict=True)
    local = (root / Path(*relative.parts)).resolve(strict=True)
    if not local.is_relative_to(root) or not local.is_file():
        raise ValueError("附件路径无效")
    with local.open("rb") as source:
        raw = source.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise AttachmentTooLarge()
    return raw


ADAPTER = "maibot-team.snowluma-adapter.adapter.napcat.file."


def download_qq_file(url: str) -> bytes:
    """Read a link issued by SnowLuma's get-file-URL action, including QQ's signed CDN IPs."""
    initial = urlsplit(url)

    def check(address: str) -> None:
        parsed = urlsplit(address)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 80, 443}
        ):
            raise ValueError("文件直链来源无效，请配置只读缓存")
        if any(
            host == root or host.endswith("." + root)
            for root in ("qq.com", "qpic.cn", "gtimg.cn", "weiyun.com")
        ):
            return
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        # Private file URLs from the QQ action can use a public IPv4 CDN address
        # with a signed /asn.com/ path. Never take the URL from chat or file content.
        from urllib.parse import parse_qs

        if not (
            isinstance(ip, ipaddress.IPv4Address)
            and ip.is_global
            and not ip.is_multicast
            and host == initial.hostname
            and parsed.path.startswith("/asn.com/")
            and parse_qs(parsed.query).get("rkey")
        ):
            raise ValueError("文件直链来源无效，请配置只读缓存")

    class QQRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            check(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    check(url)
    with build_opener(QQRedirect()).open(url, timeout=12) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise AttachmentTooLarge()
    return raw


async def attachment(
    ctx: Any, data: dict, peer_cache: str, mounted_cache: str, target: Target
) -> bytes:
    import asyncio

    if int(data.get("size") or 0) > LIMIT:
        raise ValueError("附件过大")
    file_id = str(data.get("file_id") or "")
    if file_id:
        try:
            result = await ctx.api.call(ADAPTER + "get_file", params={"file_id": file_id})
            return await asyncio.to_thread(
                decode_attachment, result, peer_cache, mounted_cache
            )
        except AttachmentTooLarge:
            raise ValueError("附件过大") from None
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
            pass

    qq_url = await attachment_url(ctx, target, data, file_id) if file_id else None
    url = qq_url or data.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ValueError("文件链接获取失败")
    reader = download_qq_file if qq_url else read_file_link
    try:
        return await asyncio.to_thread(reader, url)
    except AttachmentTooLarge:
        raise ValueError("附件过大") from None
    except (OSError, RuntimeError, ValueError):
        raise ValueError("下载json文件错误") from None


async def attachment_url(ctx: Any, target: Target, data: dict, file_id: str) -> str | None:
    params = {"file_id": file_id}
    if target.group:
        params["group_id"] = int(target.group)
        if data.get("busid"):
            params["busid"] = int(data["busid"])
        method = "get_group_file_url"
    else:
        params["user_id"] = int(target.user)
        method = "get_private_file_url"
    try:
        result = await ctx.api.call(ADAPTER + method, params=params)
    except (OSError, RuntimeError, ValueError):
        return None
    if not isinstance(result, dict) or result.get("retcode", 0) != 0:
        return None
    link = result.get("data")
    url = link.get("url") if isinstance(link, dict) else None
    return url if isinstance(url, str) and url.strip() else None


async def send_export(ctx: Any, target: Target, uid: str, payload: dict) -> None:
    encoded = base64.b64encode(
        json.dumps(payload, ensure_ascii=False).encode()
    ).decode()
    key = "group_id" if target.group else "user_id"
    action = "upload_group_file" if target.group else "upload_private_file"
    error_text = "导出失败：QQ 客户端未能发送文件"
    try:
        result = await ctx.api.call(
            ADAPTER + action,
            params={
                key: int(target.group or target.user),
                "file": "base64://" + encoded,
                "name": f"{uid}.json",
            },
        )
    except (OSError, RuntimeError, ValueError) as error:
        raise ValueError(error_text) from error
    if not isinstance(result, dict) or result.get("retcode", 0) != 0:
        raise ValueError(error_text)
