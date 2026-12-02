"""Account-scoped HoYoLAB queries and encrypted credential storage."""

from __future__ import annotations

import os
import hashlib
import re
import time
import tempfile
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from .store import Store, UID

MISSING_GAME_UID = "请先使用 #绑定UID数字 绑定游戏账号"
MISSING_GAME_AUTHORIZATION = "这个 UID 尚未绑定米游社账号，请私聊使用 #绑定CK"


def query_security_message(error: Exception) -> str | None:
    """Classify the SDK's security errors without exposing its response body."""
    try:
        from genshin.errors import GeetestError
    except ImportError:
        return None
    if not isinstance(error, GeetestError):
        return None
    if error.retcode in (5003, 10041, "5003", "10041"):
        return "米游社对该账号的查询施加了安全限制，暂时无法查询，无需重新绑定。"
    return "米游社要求完成真人验证，暂时无法查询，无需重新绑定。"


UPSERT_ACCOUNT = """INSERT INTO accounts VALUES(?,?,?,?,?)
                    ON CONFLICT(owner,game,uid) DO UPDATE SET
                    region=excluded.region,secret=excluded.secret"""


def is_overseas_uid(game: str, uid: str) -> bool:
    """Match the fixed Yunzai server rules using the full UID prefix."""
    if not UID.fullmatch(uid):
        return False
    prefix = uid[:-8]
    if game == "zzz":
        return prefix in {"10", "13", "15", "17"}
    return game in {"gs", "sr"} and prefix in {"6", "7", "8", "9", "18"}


class Vault:
    def __init__(self, store: Store):
        self.store = store
        self.keyfile = store.path.parent / "accounts.key"
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS account_state(owner TEXT,game TEXT,uid TEXT,
                        fingerprint TEXT, status TEXT, checked INTEGER, PRIMARY KEY(owner,game,uid))"""
            )

    async def check(self, owner: str, game: str, uid: str) -> str:
        """Validate one credential and tie the result to that exact binding."""
        from genshin.errors import InvalidCookies

        with self.store.connection() as db:
            row = db.execute(
                "SELECT secret FROM accounts WHERE owner=? AND game=? AND uid=?",
                (owner, game, uid),
            ).fetchone()
        if not row:
            return "未绑定"
        client = self.client(owner, game, uid)
        try:
            accounts = await client.get_game_accounts()
            status = (
                "有效"
                if any(str(a.uid) == uid and a.game == games()[game] for a in accounts)
                else "授权待更新"
            )
        except InvalidCookies:
            status = "失效"
        with self.store.connection(True) as db:
            db.execute(
                """INSERT OR REPLACE INTO account_state SELECT owner,game,uid,?,?,?
                        FROM accounts WHERE owner=? AND game=? AND uid=? AND secret=?""",
                (
                    hashlib.sha256(row[0]).hexdigest(),
                    status,
                    int(time.time()),
                    owner,
                    game,
                    uid,
                    row[0],
                ),
            )
        return status

    def admin_rows(self, account: str) -> list:
        """Read bindings for this bot and mark only matching credential versions."""
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT a.owner,a.game,a.uid,a.region,a.secret,s.fingerprint,s.status FROM accounts a
                              LEFT JOIN account_state s USING(owner,game,uid)
                              WHERE json_extract(a.owner,'$[1]')=?""",
                (account,),
            ).fetchall()
        return [
            (
                owner,
                game,
                uid,
                region,
                secret,
                (
                    status
                    if hashlib.sha256(secret).hexdigest() == fingerprint
                    else "待核验"
                ),
            )
            for owner, game, uid, region, secret, fingerprint, status in rows
        ]

    def delete_invalid(self, account: str) -> int:
        """Delete only confirmed expired credentials that have not been rebound."""
        rows = self.admin_rows(account)
        with self.store.connection(True) as db:
            return sum(
                db.execute(
                    """DELETE FROM accounts WHERE owner=? AND game=? AND uid=? AND secret=?
                    AND EXISTS(SELECT 1 FROM account_state s
                        WHERE s.owner=accounts.owner AND s.game=accounts.game AND s.uid=accounts.uid
                        AND s.fingerprint=? AND s.status='失效')""",
                    (owner, game, uid, secret, hashlib.sha256(secret).hexdigest()),
                ).rowcount
                for owner, game, uid, _, secret, status in rows
                if status == "失效"
            )

    def clear_stale_account_state(self, account: str) -> None:
        """Drop check results left by deleted or replaced bindings for this bot."""
        with self.store.connection(True) as db:
            rows = db.execute(
                """SELECT s.owner,s.game,s.uid,s.fingerprint,a.secret
                FROM account_state s LEFT JOIN accounts a USING(owner,game,uid)
                WHERE json_extract(s.owner,'$[1]')=?""",
                (account,),
            ).fetchall()
            db.executemany(
                "DELETE FROM account_state WHERE owner=? AND game=? AND uid=?",
                (
                    (owner, game, uid)
                    for owner, game, uid, fingerprint, secret in rows
                    if secret is None or hashlib.sha256(secret).hexdigest() != fingerprint
                ),
            )

    def statistics(self, account: str) -> dict:
        """Group bindings by region and passport, including the unverified count."""
        servs = {key: {"list": [], "count": {}} for key in ("mys", "hoyolab")}
        users = {}
        for owner, game, uid, region, secret, status in self.admin_rows(account):
            text = self.cipher().decrypt(secret).decode()
            match = re.search(
                r"(?:^|;\s*)(?:ltuid_v2|ltuid|account_id_v2|account_id)=(\d+)", text
            )
            passport = match[1] if match else uid
            key = "hoyolab" if region == "os" else "mys"
            users.setdefault((key, passport), set()).add(status)
        for (key, passport), states in users.items():
            status = (
                "有效"
                if "有效" in states
                else "失效" if states == {"失效"} else "待核验"
            )
            servs[key]["list"].append({"ltuid": passport, "num": status})
        for data in servs.values():
            rows = data["list"]
            data["count"] = {
                "total": len(rows),
                "normal": sum(r["num"] == "有效" for r in rows),
                "disable": sum(r["num"] == "失效" for r in rows),
                "last": sum(r["num"] == "待核验" for r in rows),
            }
        return {"count": {"last": len(users), "total": len(users)}, "servs": servs}

    def cipher(self) -> Fernet:
        if not self.keyfile.exists():
            with tempfile.NamedTemporaryFile(
                dir=self.keyfile.parent, delete=False
            ) as out:
                temporary = Path(out.name)
                try:
                    out.write(Fernet.generate_key())
                    out.flush()
                    os.fsync(out.fileno())
                    out.close()
                    try:
                        os.link(temporary, self.keyfile)
                    except FileExistsError:
                        pass
                finally:
                    temporary.unlink(missing_ok=True)
        return Fernet(self.keyfile.read_bytes())

    def save(self, owner: str, game: str, uid: str, region: str, cookie: str) -> None:
        if not UID.fullmatch(uid):
            raise ValueError("账号 UID 无效")
        encrypted = self.cipher().encrypt(cookie.encode())
        with self.store.connection(True) as db:
            db.execute(
                UPSERT_ACCOUNT,
                (owner, game, uid, region, encrypted),
            )

    def save_roles(
        self, owner: str, roles: dict[str, list[str]], region: str, cookie: str
    ) -> None:
        """Persist all verified credentials and selections in one write transaction."""
        if any(not UID.fullmatch(uid) for uids in roles.values() for uid in uids):
            raise ValueError("账号 UID 无效")
        cipher = self.cipher()
        raw = cookie.encode()
        with self.store.connection(True) as db:
            db.executemany(
                UPSERT_ACCOUNT,
                (
                    (owner, game, uid, region, cipher.encrypt(raw))
                    for game, uids in roles.items()
                    for uid in uids
                ),
            )
            for game, uids in roles.items():
                self.store._add_authorized_bindings(db, owner, game, uids)

    def delete(self, owner: str, game: str, uid: str) -> bool:
        with self.store.connection(True) as db:
            return db.execute(
                "DELETE FROM accounts WHERE owner=? AND game=? AND uid=?",
                (owner, game, uid),
            ).rowcount > 0

    def uids(self, owner: str, game: str) -> list[str]:
        """List the owner's credential-backed UIDs in binding order."""
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT uid FROM accounts WHERE owner=? AND game=? ORDER BY rowid",
                (owner, game),
            )
            return [row[0] for row in rows]

    def credential(self, owner: str, game: str, uid: str) -> tuple[str, str]:
        """Read only the exact binding selected by the owner."""
        with self.store.connection() as db:
            row = db.execute(
                "SELECT region,secret FROM accounts WHERE owner=? AND game=? AND uid=?",
                (owner, game, uid),
            ).fetchone()
        if not row:
            raise ValueError(MISSING_GAME_AUTHORIZATION)
        return row[0], self.cipher().decrypt(row[1]).decode()

    def client(self, owner: str, game: str, uid: str) -> Any:
        import genshin

        region, cookie = self.credential(owner, game, uid)
        return genshin.Client(
            cookies=cookie,
            region=genshin.Region(region),
            game=games()[game],
            uid=int(uid),
            lang="zh-cn",
        )


def games() -> dict:
    import genshin

    return {
        "gs": genshin.Game.GENSHIN,
        "sr": genshin.Game.STARRAIL,
        "zzz": genshin.Game.ZZZ,
    }


async def bind_game_roles(
    vault: Vault, owner: str, cookie: str, overseas: bool
) -> dict[str, list[str]]:
    import genshin

    if len(cookie) > 8192 or "=" not in cookie or re.search(r"[\r\n]", cookie):
        raise ValueError("凭据格式异常")
    region = genshin.Region.OVERSEAS if overseas else genshin.Region.CHINESE
    client = genshin.Client(cookies=cookie, region=region, lang="zh-cn")
    accounts = await client.get_game_accounts()
    names = {v: k for k, v in games().items()}
    roles: dict[str, list[str]] = {}
    for account in accounts:
        game = names.get(account.game)
        if game:
            uid = str(account.uid)
            roles.setdefault(game, []).append(uid)
    if not roles:
        raise ValueError("账号没有可绑定的游戏角色")
    roles = {game: list(dict.fromkeys(uids)) for game, uids in roles.items()}
    vault.save_roles(owner, roles, region.value, cookie)
    return roles


async def authenticate(vault: Vault, owner: str, cookie: str, overseas: bool) -> int:
    roles = await bind_game_roles(vault, owner, cookie, overseas)
    return sum(len(uids) for uids in roles.values())


def binding_replies(roles: dict[str, list[str]]):
    """Build the fixed user.js success message and the game-specific command list."""
    from .transport import ForwardText

    names = {"gs": "原神", "sr": "星穹铁道", "zzz": "绝区零"}
    commands = {
        "gs": (
            "原神模块支持：", "【#uid】当前绑定ck uid列表", "【#我的ck】查看当前绑定ck",
            "【#删除ck】删除当前绑定ck", "【#体力】查询当前树脂", "【#原石】查看原石札记",
            "【#原石统计】原石统计数据", "【#练度统计】角色列表数据", "【#面板】【#更新面板】面板信息",
        ),
        "sr": (
            "星穹铁道支持：", "【*uid】当前绑定ck uid列表", "【*删除ck】删除当前绑定ck",
            "【*体力】查询当前开拓力", "【*星琼】查看星琼月历", "【*星琼统计】星琼统计数据",
            "【*练度统计】角色列表数据", "【*面板】【*更新面板】面板信息",
        ),
        "zzz": ("绝区零支持：", "【%电量】查询当前电量"),
    }
    lines = ["绑定Cookie成功"]
    guide = []
    for game, name in names.items():
        if roles.get(game):
            lines.append(f"【{name}】:{', '.join(roles[game])}")
            guide.extend(commands[game])
    return "\n".join(lines), ForwardText("绑定成功：使用命令说明", ("\n".join(guide),))


async def notes(vault: Vault, owner: str, game: str, uid: str) -> tuple[str, int, int]:
    client = vault.client(owner, game, uid)
    if game == "sr":
        note = await client.get_starrail_notes(int(uid))
        return "开拓力", note.current_stamina, note.max_stamina
    if game == "zzz":
        note = await client.get_zzz_notes(int(uid))
        return "电量", note.battery_charge.current, note.battery_charge.max
    note = await client.get_genshin_notes(int(uid))
    return "树脂", note.current_resin, note.max_resin


async def ledger(
    vault: Vault, owner: str, game: str, uid: str
) -> list[tuple[str, str]]:
    client = vault.client(owner, game, uid)
    if game == "sr":
        diary = await client.get_starrail_diary(int(uid))
        return [
            ("星琼", str(diary.data.current_hcoin)),
            ("专票与通票", str(diary.data.current_rails_pass)),
        ]
    if game == "zzz":
        diary = await client.get_zzz_diary(int(uid))
        return [(x.name, str(x.num)) for x in diary.income.currencies]
    diary = await client.get_genshin_diary(int(uid))
    return [
        ("原石", str(diary.data.current_primogems)),
        ("摩拉", str(diary.data.current_mora)),
    ]
