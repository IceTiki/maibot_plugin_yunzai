"""SnowLuma conversation commands for keyword replies, repeat and recall."""

from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .store import Store
from .prefixes import normalize_prefix
from .transport import (
    ForwardText,
    Target,
    decode_attachment,
    download_qq_file,
    reply_id,
)

API = "maibot-team.snowluma-adapter.adapter.napcat."
EDIT = re.compile(r"^#(全局)?(添加|删除|消息|词条)(.*)$", re.S)
MEDIA_LIMIT = 20 * 1024 * 1024
REPEAT_TIMEOUT = 120


@dataclass
class Draft:
    group: str
    keyword: str | None
    expires: float
    parts: list[dict] = field(default_factory=list)
    size: int = 0
    origin: Target | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def message_parts(parts: list[dict], bot: str) -> list[dict]:
    """Translate normalized SDK segments into replayable OneBot message segments."""
    result = []
    for part in parts:
        kind, data = part.get("type"), part.get("data")
        if kind == "text":
            text = data.get("text") if isinstance(data, dict) else data
            if isinstance(text, str) and text:
                result.append({"type": "text", "data": {"text": text}})
        elif kind in {"image", "emoji", "record", "voice"}:
            encoded = part.get("binary_data_base64") or (
                data if isinstance(data, str) else ""
            )
            if encoded.startswith("base64://"):
                encoded = encoded[9:]
            if not encoded or len(encoded) > MEDIA_LIMIT * 4 // 3 + 4:
                raise ValueError("媒体数据无效或过大，请重新发送")
            base64.b64decode(encoded, validate=True)
            result.append(
                {
                    "type": "record" if kind in {"record", "voice"} else "image",
                    "data": {"file": "base64://" + encoded},
                }
            )
        elif kind == "at":
            qq = (
                str(data.get("qq") or data.get("user_id") or "")
                if isinstance(data, dict)
                else str(data)
            )
            if qq.isdecimal() and qq != bot:
                result.append({"type": "at", "data": {"qq": qq}})
        elif (
            kind == "face"
            and isinstance(data, dict)
            and str(data.get("id", "")).isdigit()
        ):
            result.append({"type": "face", "data": {"id": str(data["id"])}})
    return result


async def phrase_media(plugin, part: dict) -> dict:
    """Store native video and custom QQ face media by value."""
    data = part.get("data")
    metadata = data if isinstance(data, dict) else {}
    file = metadata.get("file")
    inline = part.get("binary_data_base64") or metadata.get("base64")
    if not inline and isinstance(file, str) and file.startswith("base64://"):
        inline = file
    if not inline and isinstance(data, str) and data.startswith("base64://"):
        inline = data
    try:
        if inline:
            if not isinstance(inline, str):
                raise ValueError("invalid inline media")
            inline = inline.removeprefix("base64://")
            if len(inline) > 4 * ((MEDIA_LIMIT + 2) // 3):
                raise ValueError("media too large")
            raw = base64.b64decode(inline, validate=True)
        elif url := metadata.get("url"):
            raw = await asyncio.to_thread(download_qq_file, url)
        elif isinstance(file, str) and file.startswith(("https://", "http://")):
            raw = await asyncio.to_thread(download_qq_file, file)
        else:
            raw = await asyncio.to_thread(
                decode_attachment,
                {"file": file},
                plugin.config.peer_cache,
                plugin.config.mounted_cache,
            )
        if not raw or len(raw) > MEDIA_LIMIT:
            raise ValueError("invalid media size")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        label = "视频" if part["type"] == "video" else "自定义表情"
        raise ValueError(f"词条{label}读取失败或过大，请重新发送") from error
    kind = "video" if part["type"] == "video" else "image"
    return {
        "type": kind,
        "data": {"file": "base64://" + base64.b64encode(raw).decode("ascii")},
    }


async def phrase_parts(
    plugin, target: Target, parts: list[dict], message_id: str
) -> list[dict]:
    """Recover native QQ segments that SnowLuma displays as ordinary text."""
    if re.fullmatch(r"-?[0-9]+", message_id):
        try:
            detail = await asyncio.wait_for(
                plugin.ctx.api.call(API + "message.get_msg", message_id=message_id),
                timeout=5,
            )
        except Exception:
            detail = None
        if isinstance(detail, dict):
            sender = detail.get("sender")
            sender_id = sender.get("user_id") if isinstance(sender, dict) else None
            same_sender = str(detail.get("user_id") or sender_id or "") == target.user
            same_group = str(detail.get("group_id") or "") == target.group
            raw = detail.get("message")
            if (
                same_sender
                and same_group
                and isinstance(raw, list)
                and any(
                    isinstance(part, dict)
                    and part.get("type") in {"face", "video", "mface"}
                    for part in raw
                )
            ):
                # Preserve the decoded bytes of normal images and recordings.
                media = {
                    "image": deque(
                        p for p in parts if p.get("type") in {"image", "emoji"}
                    ),
                    "record": deque(
                        p for p in parts if p.get("type") in {"record", "voice"}
                    ),
                }
                parts = [
                    media[kind].popleft() if media.get(kind) else part
                    for part in raw
                    if isinstance(part, dict) and (kind := part.get("type"))
                ]
    result = []
    for part in parts:
        kind = part.get("type")
        if kind in {"video", "mface"}:
            result.append(await phrase_media(plugin, part))
        elif kind == "face" and not isinstance(part.get("data"), dict):
            result.extend(
                message_parts(
                    [{"type": "face", "data": {"id": part.get("data")}}], target.account
                )
            )
        else:
            result.extend(message_parts([part], target.account))
    return result


class ChatTools:
    def __init__(
        self, store: Store, *, phrase_scope: tuple[str, str] | None = None
    ) -> None:
        self.store = store
        self.drafts: dict[tuple, Draft] = {}
        self.recalls: set[asyncio.Task] = set()
        self.phrase_timeouts: dict[tuple, asyncio.Task] = {}
        self.repeat_timeouts: dict[str, asyncio.Task] = {}
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS phrases(id INTEGER PRIMARY KEY, account TEXT NOT NULL,
                grp TEXT NOT NULL, word TEXT NOT NULL, parts TEXT NOT NULL)"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS phrase_key ON phrases(account,grp,word)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS phrase_order(
                id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL,
                grp TEXT NOT NULL, word TEXT NOT NULL, UNIQUE(account,grp,word))"""
            )
            self.seed_phrase_order(db, *(phrase_scope or ()))
            db.execute(
                """CREATE TABLE IF NOT EXISTS phrase_groups(owner TEXT PRIMARY KEY,
                grp TEXT NOT NULL, seen INTEGER NOT NULL)"""
            )

    @staticmethod
    def seed_phrase_order(
        db, account: str | None = None, group: str | None = None
    ) -> None:
        """Initialize legacy keywords in the order of their earliest surviving replies."""
        db.execute(
            """INSERT INTO phrase_order(account,grp,word)
            SELECT p.account,p.grp,p.word FROM phrases p
            LEFT JOIN phrase_order o ON o.account=p.account AND o.grp=p.grp AND o.word=p.word
            WHERE o.id IS NULL AND (? IS NULL OR p.account=?) AND (? IS NULL OR p.grp=?)
            GROUP BY p.account,p.grp,p.word ORDER BY min(p.id)""",
            (account, account, group, group),
        )

    async def close(self) -> None:
        tasks = [
            *self.recalls, *self.phrase_timeouts.values(), *self.repeat_timeouts.values()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.drafts.clear()
        self.phrase_timeouts.clear()
        self.repeat_timeouts.clear()

    def draft_entry(self, target: Target):
        key = target.conversation
        now = time.monotonic()
        current = self.drafts.get(key)
        if current is not None and current.expires > now:
            return key, current
        for other_key, draft in self.drafts.items():
            if (
                draft.keyword is not None
                and draft.expires > now
                and other_key[0] == target.owner
                and (not target.group or draft.group in {target.group, "global"})
            ):
                return other_key, draft
        return key, None

    def draft_for(self, target: Target) -> Draft | None:
        return self.draft_entry(target)[1]

    def finish_phrase(self, key: tuple) -> None:
        self.drafts.pop(key, None)
        task = self.phrase_timeouts.pop(key, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def start_phrase(
        self, plugin, target: Target, group: str, word: str, *, isolated: bool = False
    ) -> None:
        key = target.conversation
        if not isolated:
            for previous, draft in list(self.drafts.items()):
                if draft.keyword is not None and previous[0] == key[0]:
                    self.finish_phrase(previous)
        draft = Draft(group, word, time.monotonic() + 120, origin=target)
        self.drafts[key] = draft

        async def expire() -> None:
            await asyncio.sleep(max(0, draft.expires - time.monotonic()))
            async with draft.lock:
                if self.drafts.get(key) is not draft:
                    return
                self.finish_phrase(key)
                try:
                    await plugin.deliver(target, "操作超时已取消")
                except Exception as error:
                    plugin.ctx.logger.warning(
                        "词条超时提示失败 %s", type(error).__name__
                    )

        self.phrase_timeouts[key] = asyncio.create_task(expire())

    @staticmethod
    def trim_alias(plugin, target: Target, group: str, text: str) -> str:
        options = plugin.group_options(target, group)
        aliases = options.get("botAlias") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        for name in aliases:
            if isinstance(name, str) and name:
                text = text.removeprefix(name).lstrip()
        return text

    def group(self, target: Target) -> str:
        now = int(time.time())
        with self.store.connection() as db:
            if target.group:
                db.execute(
                    """INSERT INTO phrase_groups VALUES(?,?,?) ON CONFLICT(owner)
                    DO UPDATE SET grp=excluded.grp,seen=excluded.seen
                    WHERE grp!=excluded.grp OR seen < excluded.seen-3600""",
                    (target.owner, target.group, now),
                )
                return target.group
            row = db.execute(
                "SELECT grp FROM phrase_groups WHERE owner=? AND seen>=?",
                (target.owner, now - 30 * 86400),
            ).fetchone()
            return row[0] if row else ""

    async def authorize(self, plugin: Any, target: Target, group: str) -> str:
        if target.user in plugin.config.owners:
            return ""
        options = plugin.group_options(target, group)
        if group == "global" or options.get("addLimit", plugin.config.add_limit) == 2:
            return "暂无权限，只有主人才能操作"
        if not target.group and not options.get(
            "addPrivate", plugin.config.add_private
        ):
            return "禁止私聊添加"
        if options.get("addLimit", plugin.config.add_limit) == 1:
            try:
                member = await plugin.ctx.api.call(
                    API + "group.get_group_member_info",
                    group_id=group,
                    user_id=target.user,
                    no_cache=True,
                )
            except Exception:
                member = None
            if isinstance(member, dict) and isinstance(member.get("data"), dict):
                member = member["data"] if member.get("retcode", 0) == 0 else None
            known = isinstance(member, dict) and any(
                name in member for name in ("role", "is_admin", "is_owner")
            )
            if not known and not target.group:
                return "无法确认管理员权限，请在群内操作"
            if not known or not (
                member.get("role") in {"admin", "owner"}
                or member.get("is_admin") is True
                or member.get("is_owner") is True
            ):
                return "暂无权限，只有管理员才能操作"
        return ""

    @staticmethod
    def matches(db, account: str, group: str, word: str, include_global: bool):
        def ids(key: str) -> list[int]:
            return [
                r[0]
                for r in db.execute(
                    """SELECT id FROM phrases WHERE account=?
                AND (grp=? OR (? AND grp='global')) AND word=?
                ORDER BY CASE WHEN grp=? THEN 0 ELSE 1 END,id""",
                    (account, group, include_global, key, group),
                )
            ]

        found = ids(word)
        if found:
            return found, word
        suffix = re.search(r"[0-9]+$", word)
        if suffix:
            for i in range(suffix.start(), len(word)):
                digits = word[i:].lstrip("0")
                if not digits or len(digits) > 9:
                    continue
                candidates = ids(word[:i])
                number = int(digits)
                if number <= len(candidates):
                    return candidates[number - 1 : number], f"{word[:i]}({number})"
        return [], word

    def phrase_list(
        self, account: str, group: str, search: str
    ) -> ForwardText | str | None:
        listing = search.startswith("列表")
        with self.store.connection(True) as db:
            self.seed_phrase_order(db, account, group)
            total = db.execute(
                "SELECT count(DISTINCT word) FROM phrases WHERE account=? AND grp=?",
                (account, group),
            ).fetchone()[0]
            if not total:
                return "暂无消息"
            if listing:
                page_text = search.removeprefix("列表").strip() or "1"
                if not re.fullmatch(r"[0-9]{1,9}", page_text):
                    return None
                number = int(page_text)
                if not number or (number - 1) * 100 >= total:
                    return None
                offset = (number - 1) * 100
                count = total
            else:
                offset = 0
                count = db.execute(
                    """SELECT count(DISTINCT word) FROM phrases WHERE account=? AND grp=?
                    AND instr(word,?)>0""",
                    (account, group, search),
                ).fetchone()[0]
            rows = db.execute(
                """SELECT p.word,COUNT(*) FROM phrases p
                JOIN phrase_order o ON o.account=p.account AND o.grp=p.grp AND o.word=p.word
                WHERE p.account=? AND p.grp=? AND instr(p.word,?)>0
                GROUP BY o.id,p.word ORDER BY o.id DESC LIMIT 100 OFFSET ?""",
                (account, group, "" if listing else search, offset),
            ).fetchall()
        if not rows:
            return None
        title = (
            f"消息列表：第{number}页，共{count}条"
            if listing
            else f"消息{search}：共{count}条"
        )
        body = "\n".join(
            f"{count - offset - i}. {word}({n})" for i, (word, n) in enumerate(rows)
        )
        messages = (title, body)
        if listing and count > 100:
            messages += (f"更多内容请翻页查看\n如：#消息列表{number + 1}",)
        return ForwardText(title, messages)

    async def send_parts(self, plugin, target, parts, delay=0):
        group = bool(target.group)
        api = "group.send_group_msg" if group else "message.send_private_msg"
        payload = {"group_id": target.group} if group else {"user_id": target.user}
        reply = await plugin.ctx.api.call(
            API + api, params={**payload, "message": parts}
        )
        if not isinstance(reply, dict) or reply.get("retcode") != 0:
            raise ValueError("QQ 投递失败")
        plugin.status.record(target, "send", [p.get("type", "text") for p in parts])
        message_id = (reply.get("data") or {}).get("message_id")
        if delay > 0 and message_id:

            async def recall_later():
                await asyncio.sleep(delay)
                try:
                    response = await plugin.ctx.api.call(
                        API + "message.delete_msg", message_id=message_id
                    )
                    if not isinstance(response, dict) or response.get("retcode") != 0:
                        raise ValueError("QQ 撤回失败")
                except Exception as error:
                    plugin.ctx.logger.warning("延时撤回失败 %s", type(error).__name__)

            task = asyncio.create_task(recall_later())
            self.recalls.add(task)
            task.add_done_callback(self.recalls.discard)
        return str(message_id) if message_id is not None else ""

    async def send_phrase_reply(self, plugin, target, send, *args) -> None:
        try:
            await send(*args)
        except (ValueError, TypeError, RuntimeError) as error:
            plugin.ctx.logger.warning("消息操作失败 %s", type(error).__name__)
            await plugin.deliver(
                target,
                plugin.safe_error(error) if isinstance(error, ValueError)
                else "QQ 消息操作失败",
            )

    async def capture_phrase(
        self, plugin, target, key, draft, text, parts, message_id, *, exact_phrase=False,
        on_phrase_created=None,
    ):
        async with draft.lock:
            if self.drafts.get(key) is not draft:
                return False
            origin = draft.origin or target

            def reply(value):
                plugin.enqueue(
                    origin,
                    partial(self.send_phrase_reply, plugin, target, plugin.deliver, target, value),
                )
                return True

            if text == "#取消":
                self.finish_phrase(key)
                return reply("已取消")
            if "#结束添加" in text:
                self.finish_phrase(key)
                if not draft.parts:
                    return reply("添加错误：没有添加内容")
                denied = await self.authorize(plugin, origin, draft.group)
                if denied:
                    return reply(denied)
                serialized = json.dumps(draft.parts, ensure_ascii=False)
                with self.store.connection(True) as db:
                    if exact_phrase:
                        collision = db.execute(
                            "SELECT 1 FROM phrases WHERE account=? AND grp IN (?,'global') AND word=? LIMIT 1",
                            (target.account, draft.group, draft.keyword),
                        ).fetchone()
                        if collision:
                            return reply("发现同名词条，试用已停止。")
                    else:
                        self.seed_phrase_order(db, target.account, draft.group)
                    db.execute(
                        "INSERT OR IGNORE INTO phrase_order(account,grp,word) VALUES(?,?,?)",
                        (target.account, draft.group, draft.keyword),
                    )
                    row_id = db.execute(
                        "INSERT INTO phrases(account,grp,word,parts) VALUES(?,?,?,?)",
                        (
                            target.account,
                            draft.group,
                            draft.keyword,
                            serialized,
                        ),
                    ).lastrowid
                    count = db.execute(
                        "SELECT count(*) FROM phrases WHERE account=? AND grp=? AND word=?",
                        (target.account, draft.group, draft.keyword),
                    ).fetchone()[0]
                if on_phrase_created is not None:
                    on_phrase_created(row_id, serialized)
                label = draft.keyword + (f"({count})" if count > 1 else "")
                return reply("添加成功：" + label)
            translated = await phrase_parts(plugin, target, parts, message_id)
            size = len(json.dumps(translated, ensure_ascii=False).encode())
            if (
                draft.size + size > MEDIA_LIMIT * 4 // 3
                or len(draft.parts) + len(translated) > 128
            ):
                return reply("本词条内容过多，请结束添加或取消")
            draft.parts.extend(translated)
            draft.size += size
            return True

    def repeat(
        self, plugin, target: Target, text: str, parts: list[dict], source: str
    ) -> bool:
        if target.user not in plugin.config.owners or not plugin.enabled_for(
            target, {"复读", "主动复读"}
        ):
            return False
        key = target.owner
        if task := self.repeat_timeouts.pop(key, None):
            task.cancel()

            async def replay() -> None:
                try:
                    translated = await phrase_parts(plugin, target, parts, source)
                    if translated:
                        await self.send_parts(plugin, target, translated, 5)
                except (ValueError, OSError):
                    await plugin.deliver(target, "复读消息失败")

            plugin.enqueue(target, replay)
            return True
        if text != "#复读":
            return False

        async def timeout_notice() -> None:
            if source:
                await self.send_parts(plugin, target, [
                    {"type": "reply", "data": {"id": source}},
                    {"type": "text", "data": {"text": "操作超时已取消"}},
                ])
            else:
                await plugin.deliver(target, "操作超时已取消")

        async def expired() -> None:
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            self.repeat_timeouts.pop(key, None)
            plugin.enqueue(target, timeout_notice)

        async def prompt() -> None:
            if target.group:
                await plugin._mention_sender(target, "请发送要复读的内容")
            else:
                await plugin.deliver(target, "请发送要复读的内容")

        deadline = time.monotonic() + REPEAT_TIMEOUT
        self.repeat_timeouts[key] = asyncio.create_task(expired())
        plugin.enqueue(target, prompt)
        return True

    def recall(
        self,
        plugin,
        target: Target,
        parts: list[dict],
        message_id: str,
        explicit_id=None,
    ) -> bool:
        if target.user not in plugin.config.owners or not plugin.enabled_for(
            target, {"回复撤回"}
        ):
            return False
        command_id = reply_id({"type": "reply", "data": message_id})
        reference = reply_id({"type": "reply", "data": explicit_id})
        ids = [command_id] if command_id else []
        if reference:
            ids.append(reference)
        else:
            ids.extend(rid for part in parts if (rid := reply_id(part)))

        async def recall_messages() -> None:
            failed = 0
            for rid in dict.fromkeys(ids):
                try:
                    response = await plugin.ctx.api.call(
                        API + "message.delete_msg", message_id=rid
                    )
                    if not isinstance(response, dict) or response.get("retcode") != 0:
                        failed += 1
                except Exception as error:
                    plugin.ctx.logger.warning("撤回消息失败 %s", type(error).__name__)
                    failed += 1
            if failed:
                await plugin.deliver(target, f"有 {failed} 条消息未能撤回")

        if ids:
            plugin.enqueue(target, recall_messages)
        return True

    async def handle(
        self,
        plugin,
        target: Target,
        content: str,
        parts: list[dict],
        message_id: str,
        reserved: bool = False,
        *,
        phrase_finish: str = "#结束添加",
        exact_phrase: bool = False,
        expected_phrase_id: int | None = None,
        expected_phrase_parts: str | None = None,
        on_phrase_created=None,
    ) -> bool:
        key = target.conversation
        now = time.monotonic()
        self.drafts = {
            k: v
            for k, v in self.drafts.items()
            if v.expires > now or k in self.phrase_timeouts
        }
        draft_key, draft = self.draft_entry(target)
        text = content.strip()
        canonical = normalize_prefix(
            text, slash_to_hash=getattr(plugin.config, "slash_to_hash", True)
        )
        if text in {"撤回", "#撤回"}:
            return self.recall(plugin, target, parts, message_id)

        def reply(value):
            plugin.enqueue(
                target,
                partial(self.send_phrase_reply, plugin, target, plugin.deliver, target, value),
            )
            return True

        if draft:
            if draft.keyword is not None:
                return await self.capture_phrase(
                    plugin, target, draft_key, draft, canonical, parts, message_id,
                    exact_phrase=exact_phrase,
                    on_phrase_created=on_phrase_created,
                )
            if text == "#取消":
                self.drafts.pop(key, None)
                return reply("已取消")
            translated = message_parts(parts, target.account)
            self.drafts.pop(key, None)
            if translated and target.user in plugin.config.owners:
                await self.send_parts(plugin, target, translated, 5)
            return True

        if (
            not content
            or reserved
            or not plugin.config.keyword_replies
            or not plugin.enabled_for(target, {"添加消息"})
        ):
            return False
        group = target.group if exact_phrase else self.group(target)
        match = EDIT.fullmatch(canonical)
        if match:
            global_word, op, word = match.groups()
            group = "global" if global_word else group
            if not group:
                return (
                    reply("请先在群内触发消息，确定添加的群")
                    if op == "添加"
                    else False
                )
            if (
                group != "global"
                and plugin.config.groups
                and group not in plugin.config.groups
            ):
                return False
            word = word.strip()
            if op in {"消息", "词条"}:
                result = self.phrase_list(target.account, group, word)
                return reply(result) if result is not None else False
            if not exact_phrase:
                word = self.trim_alias(plugin, target, group, word)
            denied = await self.authorize(plugin, target, group)
            if denied:
                return reply(denied)
            if not word:
                return reply(op + "错误：没有关键词")
            if op == "添加":
                self.start_phrase(plugin, target, group, word, isolated=exact_phrase)
                prompt = f"请发送添加内容，完成后发送{phrase_finish}"
                original = reply_id({"type": "reply", "data": message_id})
                if not original:
                    return reply(prompt)
                prompt_parts = [{"type": "reply", "data": {"id": original}}]
                if target.group:
                    prompt_parts.append({"type": "at", "data": {"qq": target.user}})
                prompt_parts.append({"type": "text", "data": {"text": prompt}})
                plugin.enqueue(
                    target,
                    partial(
                        self.send_phrase_reply,
                        plugin,
                        target,
                        self.send_parts,
                        plugin,
                        target,
                        prompt_parts,
                    ),
                )
                return True
            with self.store.connection(True) as db:
                if exact_phrase:
                    deleted = db.execute(
                        """DELETE FROM phrases
                        WHERE id=? AND account=? AND grp=? AND word=? AND parts=?
                        AND (SELECT COUNT(*) FROM phrases
                             WHERE account=? AND grp IN (?,'global') AND word=?) = 1""",
                        (
                            expected_phrase_id,
                            target.account,
                            group,
                            word,
                            expected_phrase_parts,
                            target.account,
                            group,
                            word,
                        ),
                    ).rowcount
                    found, label, key = bool(deleted), word, word
                else:
                    found, label = self.matches(db, target.account, group, word, False)
                    if found:
                        self.seed_phrase_order(db, target.account, group)
                        key = db.execute(
                            "SELECT word FROM phrases WHERE id=?", (found[0],)
                        ).fetchone()[0]
                        db.executemany(
                            "DELETE FROM phrases WHERE id=?", [(i,) for i in found]
                        )
                if found:
                    db.execute(
                        """DELETE FROM phrase_order WHERE account=? AND grp=? AND word=?
                        AND NOT EXISTS (
                            SELECT 1 FROM phrases WHERE account=? AND grp=? AND word=?
                        )""",
                        (target.account, group, key) * 2,
                    )
            return reply(
                "删除成功：" + label if found else "删除错误：没有添加此关键词"
            )
        if (
            not group
            or len(text) > 256
            or any(part.get("type") != "text" for part in parts)
            or (plugin.config.groups and group not in plugin.config.groups)
        ):
            return False
        with self.store.connection() as db:
            if not exact_phrase:
                text = self.trim_alias(plugin, target, group, text)
            found, _ = self.matches(db, target.account, group, text, True)
            if not found:
                return False
            payload = json.loads(
                db.execute(
                    "SELECT parts FROM phrases WHERE id=?", (random.choice(found),)
                ).fetchone()[0]
            )
        prefix = []
        options = plugin.group_options(target, group)
        if options.get("addReply", plugin.config.add_reply) and message_id:
            prefix.append({"type": "reply", "data": {"id": message_id}})
        if options.get("addAt", plugin.config.add_at) and target.group:
            prefix.append({"type": "at", "data": {"qq": target.user}})
        plugin.enqueue(
            target,
            partial(
                self.send_phrase_reply, plugin, target, self.send_parts,
                plugin, target, prefix + payload, options.get("addRecall", plugin.config.add_recall),
            ),
        )
        return True
