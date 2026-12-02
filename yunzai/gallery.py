"""User-supplied character illustrations kept in the plugin's own database."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import random
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .chat_tools import API
from .media import ROOT, asset_bytes
from .store import Store
from .transport import Target, decode_attachment, reply_id, send_forward

UPLOAD = re.compile(r"#?\s*(?:喵喵)?(?:上传|添加)(.+?)(照片|写真|图片|图像|面板图)\s*")
DELETE = re.compile(r"#?\s*(?:喵喵)?(?:移除|清除|删除)(.+?)面板图\s*(\d*)")
LIST = re.compile(r"#?\s*(.+?)面板图列表")
PREFIX = "user-gallery/"
FORMATS = {"PNG": "png", "WEBP": "webp", "JPEG": "jpg", "GIF": "gif"}


@dataclass(frozen=True)
class GalleryCommand:
    game: str
    char_id: str
    name: str
    upload_kind: str | None
    delete_index: str | None


def identify(raw: bytes) -> tuple[str, int, int]:
    try:
        with Image.open(io.BytesIO(raw)) as img:
            ext = FORMATS[img.format]
            width, height = img.size
            if width * height > 24_000_000:
                raise ValueError("图片尺寸太大了")
            img.verify()
    except (OSError, KeyError, Image.DecompressionBombError):
        raise ValueError("图片格式不受支持") from None
    digest = hashlib.sha256(raw).hexdigest()
    return f"{PREFIX}{digest}.{ext}", width, height


class Gallery:
    def __init__(self, store: Store):
        self.store = store
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS gallery(account TEXT, game TEXT, id TEXT, kind TEXT,
                       asset TEXT, width INTEGER, height INTEGER, image BLOB,
                       PRIMARY KEY(account,game,id,kind,asset))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS hidden_panel_images(
                       account TEXT, asset TEXT, PRIMARY KEY(account,asset))"""
            )

    def images(self, account: str, game: str, char_id: str, kind: str) -> list[tuple]:
        with self.store.connection() as db:
            return db.execute(
                "SELECT asset,width,height FROM gallery WHERE account=? AND game=? AND id=? AND kind=? ORDER BY rowid",
                (account, game, char_id, kind),
            ).fetchall()

    def read(self, account: str, asset: str) -> bytes:
        if not asset.startswith(PREFIX):
            with self.store.connection() as db:
                if db.execute(
                    "SELECT 1 FROM hidden_panel_images WHERE account=? AND asset=?",
                    (account, asset),
                ).fetchone():
                    raise ValueError("这张图片已从图库删除")
            return asset_bytes(asset)
        with self.store.connection() as db:
            row = db.execute(
                "SELECT image FROM gallery WHERE account=? AND asset=? LIMIT 1",
                (account, asset),
            ).fetchone()
        if not row:
            raise ValueError("这张图片已从图库删除")
        return row[0]

    def store_images(
        self, target: Target, game: str, char_id: str, kind: str, items: list[bytes]
    ) -> int:
        added = 0
        with self.store.connection(True) as db:
            for raw in items:
                key, w, h = identify(raw)
                added += db.execute(
                    "INSERT OR IGNORE INTO gallery VALUES(?,?,?,?,?,?,?,?)",
                    (target.account, game, char_id, kind, key, w, h, raw),
                ).rowcount
        return added

    def choose(
        self, account: str, game: str, char_id: str, kind: str, static: dict | None
    ) -> dict | None:
        rows = self.images(account, game, char_id, kind)
        choices = [
            {"img": key, "width": w, "height": h, "mode": "left" if w > h else "bottom"}
            for key, w, h in rows
        ]
        if static:
            choices.append(static)
        return random.choice(choices) if choices else None

    def panel_sample(
        self, account: str, game: str, char_id: str
    ) -> tuple[str, int, bytes] | None:
        """Pick one upload and its pool weight from the same SQLite snapshot."""
        with self.store.connection() as db:
            db.execute("BEGIN")
            assets = db.execute(
                "SELECT asset FROM gallery WHERE account=? AND game=? AND id=? AND kind='profile'",
                (account, game, char_id),
            ).fetchall()
            if not assets:
                return None
            (asset,) = random.choice(assets)
            (raw,) = db.execute(
                """SELECT image FROM gallery
                WHERE account=? AND game=? AND id=? AND kind='profile' AND asset=?""",
                (account, game, char_id, asset),
            ).fetchone()
            return asset, len(assets), raw

    def hidden_panel_images(self, account: str) -> list[str]:
        with self.store.connection() as db:
            return list(self._hidden(db, account))

    @staticmethod
    def _hidden(db: sqlite3.Connection, account: str) -> set[str]:
        return {
            asset
            for (asset,) in db.execute(
                "SELECT asset FROM hidden_panel_images WHERE account=?", (account,)
            )
        }

    @staticmethod
    def panel_sources() -> list[str]:
        """Return the configured source paths relative to the read-only resource root."""
        root = Path(
            os.getenv("YUNZAI_MIAO_RESOURCES", ROOT / "engine/visuals")
        ).resolve()
        sources = []
        for name in os.getenv("YUNZAI_PANEL_GALLERY_SOURCES", "").split(os.pathsep):
            if not name.strip():
                continue
            try:
                directory = (root / name.strip()).resolve()
            except (OSError, RuntimeError):
                continue
            if directory.is_relative_to(root):
                sources.append(directory.relative_to(root).as_posix())
        return list(dict.fromkeys(sources)) or ["profile"]

    @staticmethod
    def _panel_files(root: Path, base: Path, name: str) -> list[str]:
        if not base.resolve().is_relative_to(root):
            return []
        try:
            nested = sorted((base / name).iterdir())
        except OSError:
            nested = []
        return [
            p.relative_to(root).as_posix()
            for p in [
                *(base / (name + "." + ext) for ext in ("webp", "png", "jpg", "jpeg")),
                *nested,
            ]
            if p.is_file()
            and p.resolve().is_relative_to(root)
            and p.suffix.lower() in {".webp", ".png", ".jpg", ".jpeg"}
        ]

    @staticmethod
    def _panel_root() -> Path:
        return Path(
            os.getenv("YUNZAI_MIAO_RESOURCES", ROOT / "engine/visuals")
        ).resolve()

    @classmethod
    def installed(cls, name: str) -> list[str]:
        root = cls._panel_root()
        found = []
        for directory in cls.panel_sources():
            source = root / directory
            for base in (source / "normal-character", source):
                found.extend(cls._panel_files(root, base, name))
        return list(dict.fromkeys(found))

    def _deletable_panel(
        self,
        db: sqlite3.Connection,
        account: str,
        game: str,
        char_id: str,
        legacy: list[str],
        hidden: set[str],
    ) -> list[tuple[int | None, str]]:
        rows = db.execute(
            """SELECT rowid,asset FROM gallery
            WHERE account=? AND game=? AND id=? AND kind='profile' ORDER BY rowid""",
            (account, game, char_id),
        ).fetchall()
        return [(None, asset) for asset in legacy if asset not in hidden] + rows

    def _legacy_panel_images(self, name: str) -> list[str]:
        root = self._panel_root()
        return self._panel_files(root, root / "profile/normal-character", name)

    def panel_listing(
        self, account: str, game: str, char_id: str, name: str
    ) -> tuple[list[str], list[str]]:
        legacy = self._legacy_panel_images(name)
        with self.store.connection() as db:
            db.execute("BEGIN")
            hidden = self._hidden(db, account)
            deletable = [
                asset
                for _, asset in self._deletable_panel(db, account, game, char_id, legacy, hidden)
            ]
        seen = set(legacy) | hidden
        return deletable, [asset for asset in self.installed(name) if asset not in seen]

    async def inputs(
        self, plugin, target: Target, parts: list[dict], limit: int
    ) -> list[bytes]:
        sources = list(parts)
        if not any(p.get("type") in {"image", "node", "forward"} for p in sources):
            mid = next((mid for part in parts if (mid := reply_id(part))), "")
            if mid:
                msg = (
                    await plugin.ctx.api.call(API + "message.get_msg", message_id=mid)
                    or {}
                )
                group = str(msg.get("group_id") or "")
                sender = str(
                    msg.get("user_id") or (msg.get("sender") or {}).get("user_id") or ""
                )
                recipient = str(msg.get("target_id") or msg.get("peer_id") or "")
                same_private = (
                    sender == target.user and recipient in {"", target.account}
                ) or (
                    sender == target.account and recipient == target.user
                )
                if group == target.group and (target.group or same_private):
                    sources = msg.get("message") or []
        images = []
        pending = [(sources, 0)]
        visited = set()
        count = 0
        while pending:
            value, depth = pending.pop()
            if depth > 12:
                raise ValueError("合并转发嵌套过深")
            if isinstance(value, list):
                if count + len(value) > 500:
                    raise ValueError("转发内容过多，请分批上传")
                count += len(value)
                pending.extend((item, depth + 1) for item in reversed(value))
                continue
            if not isinstance(value, dict):
                continue
            kind, data = value.get("type"), value.get("data") or {}
            if kind == "image":
                images.append(value)
                if len(images) > 32:
                    raise ValueError("请分批上传，每次最多32张图片")
            elif kind == "forward" and isinstance(data, dict):
                fid = str(data.get("id") or data.get("message_id") or "")
                if fid and fid not in visited:
                    if len(visited) >= 12:
                        raise ValueError("转发内容过多，请分批上传")
                    visited.add(fid)
                    packet = (
                        await plugin.ctx.api.call(
                            API + "message.get_forward_msg", id=fid
                        )
                        or {}
                    )
                    pending.append((packet, depth + 1))
            elif kind in {"node", "seglist"}:
                pending.append((data, depth + 1))
            elif not kind:
                for field in ("messages", "message", "content", "data"):
                    if isinstance(value.get(field), (list, dict)):
                        pending.append((value[field], depth + 1))
                        break
        out = []
        for part in images:
            data = part.get("data")
            encoded = part.get("binary_data_base64") or (
                data
                if isinstance(data, str)
                else (
                    str(data.get("file", ""))
                    if isinstance(data, dict)
                    and str(data.get("file", "")).startswith("base64://")
                    else ""
                )
            )
            if encoded:
                encoded = encoded.removeprefix("base64://")
                if len(encoded) > 4 * ((limit + 2) // 3):
                    raise ValueError("添加失败：图片太大了")
                raw = base64.b64decode(encoded, validate=True)
            else:
                file = data.get("file") if isinstance(data, dict) else None
                if not file:
                    continue
                resp = await plugin.ctx.api.call(
                    API + "file.get_image", params={"file": file}
                )
                raw = decode_attachment(
                    resp, plugin.config.peer_cache, plugin.config.mounted_cache
                )
            if len(raw) > limit or sum(map(len, out)) + len(raw) > 32 * 1024 * 1024:
                raise ValueError("添加失败：图片太大了")
            out.append(raw)
        return out

    def match_command(self, target: Target, text: str) -> GalleryCommand | None:
        """Resolve only complete commands for a recognized character."""
        upload, delete, listing = (
            rx.fullmatch(text.strip()) for rx in (UPLOAD, DELETE, LIST)
        )
        match = upload or delete or listing
        if not match:
            return None
        from .character_card import INDEX, resolve

        requested = match[1].strip()
        game, requested = (
            ("sr", requested[2:]) if requested.startswith("星铁") else ("gs", requested)
        )
        char = resolve(
            self.store.alias("account:" + target.account, game, requested), game
        )
        if not char:
            return None
        game, char_id = char
        name = INDEX[game]["chars"][char_id]["name"]
        upload_kind = (
            ("profile" if upload[2] == "面板图" else "card") if upload else None
        )
        return GalleryCommand(
            game, char_id, name, upload_kind, delete[2] if delete else None
        )

    def delete_panel(self, account: str, game: str, char_id: str, index: str) -> bool:
        from .character_card import INDEX

        if not re.fullmatch(r"[0-9]{1,7}", index) or int(index) == 0:
            return False
        name = INDEX[game]["chars"][char_id]["name"]
        with self.store.connection(True) as db:
            rows = self._deletable_panel(
                db,
                account,
                game,
                char_id,
                self._legacy_panel_images(name),
                self._hidden(db, account),
            )
            offset = int(index) - 1
            if offset >= len(rows):
                return False
            rowid, asset = rows[offset]
            if rowid is None:
                db.execute(
                    "INSERT INTO hidden_panel_images VALUES(?,?)", (account, asset)
                )
            else:
                db.execute("DELETE FROM gallery WHERE rowid=?", (rowid,))
            return True

    async def handle(
        self, plugin, target: Target, command: GalleryCommand, parts: list[dict]
    ) -> None:
        game, char_id, name = command.game, command.char_id, command.name
        kind, delete = command.upload_kind, command.delete_index
        listing = kind is None and delete is None
        opts = plugin.group_options(target)
        if not listing and target.user not in plugin.config.owners:
            permission = opts.get("imgAddLimit", plugin.config.image_permission)
            if not target.group or permission == 2:
                await plugin.deliver(
                    target, "只有主人才能" + ("添加..." if kind else "删除...")
                )
                return
            if permission == 1:
                member = await plugin.ctx.api.call(
                    API + "group.get_group_member_info",
                    group_id=target.group,
                    user_id=target.user,
                    no_cache=True,
                )
                if (member or {}).get("role") not in {"owner", "admin"}:
                    await plugin.deliver(
                        target, "只有管理员才能" + ("添加..." if kind else "删除...")
                    )
                    return
        if kind:
            limit = max(1, min(32, int(opts.get("imgMaxSize", 5)))) * 1024 * 1024
            data = await self.inputs(plugin, target, parts, limit)
            if not data:
                result = "消息中未找到图片，请将要发送的图片与消息一同发送或引用要添加的图像.."
            else:
                count = await asyncio.to_thread(
                    self.store_images, target, game, char_id, kind, data
                )
                result = f"成功添加{count}张{name}{'面板图' if kind=='profile' else '图片'}。"
        elif delete is not None:
            if not delete:
                result = f"删除哪张捏？请输入数字序列号,可输入【#{name}面板图列表】查看序列号"
            elif await asyncio.to_thread(
                self.delete_panel, target.account, game, char_id, delete
            ):
                result = "删除成功"
            else:
                result = "删除失败，请检查序列号是否正确"
        elif plugin.option("original_pic") in {0, 1, 4}:
            result = "已禁止获取面板图列表"
        else:
            deletable, readonly = await asyncio.to_thread(
                self.panel_listing, target.account, game, char_id, name
            )
            if deletable or readonly:
                entries = [
                    (
                        f"当前查看的是{name}面板图,共{len(deletable)}张，可输入【#删除{name}面板图(序列号)】进行删除",
                        None,
                    )
                ]
                entries.extend((f"{i}.", asset) for i, asset in enumerate(deletable, 1))
                if readonly:
                    entries.append(
                        (f"以下{len(readonly)}张来自自定义图库，仅展示，无法删除", None)
                    )
                    entries.extend(
                        (f"自定义图库 {i}.", asset)
                        for i, asset in enumerate(readonly, 1)
                    )
                nodes = []
                size = 0
                for label, asset in entries:
                    image = ""
                    if asset is not None:
                        raw = await asyncio.to_thread(self.read, target.account, asset)
                        image = base64.b64encode(raw).decode()
                    if nodes and (
                        len(nodes) >= 90 or size + len(image) > 12 * 1024 * 1024
                    ):
                        try:
                            await send_forward(
                                plugin.ctx, target, nodes, f"{name}面板图列表"
                            )
                        except RuntimeError:
                            await plugin.deliver(target, "风控了，可私聊查看")
                            return
                        nodes = []
                        size = 0
                    content = [{"type": "text", "data": {"text": label}}]
                    if image:
                        content.append(
                            {"type": "image", "data": {"file": "base64://" + image}}
                        )
                    nodes.append(
                        {
                            "type": "node",
                            "data": {
                                "name": "麦麦",
                                "uin": target.account,
                                "content": content,
                            },
                        }
                    )
                    size += len(image)
                try:
                    await send_forward(plugin.ctx, target, nodes, f"{name}面板图列表")
                except RuntimeError:
                    await plugin.deliver(target, "风控了，可私聊查看")
                return
            result = f"暂无{name}的角色面板图"
        await plugin.deliver(target, result)
