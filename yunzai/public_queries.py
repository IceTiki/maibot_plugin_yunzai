"""Operator-managed credentials reserved for official public Genshin profile reads."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

from .hoyo import MISSING_GAME_AUTHORIZATION, Vault
from .store import UID
from .transport import Target

PATTERN = r"(?:配置(?:公共查询)?c(?:oo)?k(?:ie)?|使用(?:全部|用户)ck|(?:取消)?共享查询ck|删除公共查询ck)"
VISIBLE = r"(?:角色|角色卡片|角色3|(?:[四五45]星)?武器|宝箱|成就|尘歌壶|家园|探索|探险|声望|探索度|探险度|(?:本期|上期|往期)?(?:深渊|深境|深境螺旋)(?:本期|上期|往期)?(?:第?(?:九|十|十一|十二|\d{1,2})层)?|(?:本期|上期)?(?:幻想真境剧诗|幻想|剧诗))"
ESTIMATED_LIMIT = 30
MAX_CANDIDATE_SCORE = 60
POOL_LIMIT = 20


def query_day() -> str:
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


class PublicQuotaError(ValueError):
    """The public pool cannot take a new UID allocation today."""


class PublicClient:
    # These are the public profile operations used by chronicle and battle_summary.
    ALLOWED = {"get_genshin_spiral_abyss", "request_game_record"}

    def __init__(self, pool, target, slot, version, client):
        self.pool = pool
        self.target = target
        self.slot = slot
        self.version = version
        self.client = client

    def _require_current_grant(self) -> None:
        with self.pool.vault.store.connection() as db:
            active = self.pool.candidates(db, self.target.account)
            invalid = db.execute(
                """SELECT 1 FROM public_query_block
                WHERE account=? AND slot=? AND version=? AND day=''""",
                (self.target.account, self.slot, self.version),
            ).fetchone()
        if invalid or not any(
            slot == self.slot and version == self.version for slot, version, _ in active
        ):
            raise ValueError("公共查询授权已失效，请重新查询")

    def __getattr__(self, method):
        if method == "default_game":
            return self.client.default_game
        if method not in self.ALLOWED:
            raise AttributeError(method)

        async def request(*args, **kwargs):
            from genshin.errors import InvalidCookies, TooManyRequests

            if method == "request_game_record" and (
                not args or args[0] not in {"index", "character/list", "gcg/basicInfo"}
            ):
                raise ValueError("此接口需要本人授权")
            self._require_current_grant()
            try:
                result = await getattr(self.client, method)(*args, **kwargs)
            except InvalidCookies:
                self.pool.block(
                    self.target.account, self.slot, self.version, invalid=True
                )
                raise ValueError("公共查询授权已失效，请重新查询") from None
            except TooManyRequests:
                self.pool.block(
                    self.target.account, self.slot, self.version, invalid=False
                )
                raise PublicQuotaError("公共查询已达今日上限，请稍后重试") from None
            self._require_current_grant()
            return result

        return request


class PublicQueries:
    def __init__(self, vault: Vault):
        self.vault = vault
        with vault.store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS public_query_accounts(account TEXT, uid TEXT,
                       secret BLOB,PRIMARY KEY(account,uid))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS public_query_opt_in(owner TEXT,
                       uid TEXT,version TEXT,PRIMARY KEY(owner,uid))"""
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS public_query_settings(account TEXT PRIMARY KEY, allow_users INTEGER)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS public_query_usage(
                   account TEXT, day TEXT, slot TEXT, uid TEXT,
                   PRIMARY KEY(account,day,slot,uid))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS public_query_block(
                   account TEXT, slot TEXT, version TEXT, day TEXT,
                   PRIMARY KEY(account,slot,version,day))"""
            )

    async def configure(self, target: Target, cookie: str) -> str:
        import genshin

        if not 0 < len(cookie) <= 8192 or any(c in cookie for c in "\r\n"):
            raise ValueError("凭据格式异常")
        allowed = {
            "ltoken",
            "ltoken_v2",
            "ltuid",
            "ltuid_v2",
            "ltmid_v2",
            "account_id",
            "account_id_v2",
            "account_mid_v2",
            "cookie_token",
            "cookie_token_v2",
            "login_uid",
        }
        cookie = "; ".join(
            item.strip()
            for item in cookie.split(";")
            if item.strip().partition("=")[0] in allowed
        )
        client = genshin.Client(
            cookies=cookie, region=genshin.Region.CHINESE, lang="zh-cn"
        )
        roles = await client.get_game_accounts()
        uid = next(
            (str(role.uid) for role in roles if role.game == genshin.Game.GENSHIN), ""
        )
        if not uid:
            raise ValueError("该授权未返回原神角色")
        encrypted = self.vault.cipher().encrypt(cookie.encode())
        with self.vault.store.connection(True) as db:
            count = db.execute(
                "SELECT count(*) FROM public_query_accounts WHERE account=?",
                (target.account,),
            ).fetchone()[0]
            previous = db.execute(
                "SELECT secret FROM public_query_accounts WHERE account=? AND uid=?",
                (target.account, uid),
            ).fetchone()
            if previous and self.vault.cipher().decrypt(previous[0]) == cookie.encode():
                return "配置公共cookie错误：该ck已配置"
            if not previous and count >= POOL_LIMIT:
                return f"配置公共cookie错误：公共查询池最多{POOL_LIMIT}个"
            db.execute(
                "INSERT OR REPLACE INTO public_query_accounts VALUES(?,?,?)",
                (target.account, uid, encrypted),
            )
        return f"配置公共ck成功：当前共{count + int(not previous)}个"

    async def refresh(self, account: str) -> tuple[int, int]:
        """Recheck dedicated credentials without consuming public query allowances."""
        import genshin
        from genshin.errors import InvalidCookies

        with self.vault.store.connection() as db:
            choices = [
                (slot, version, secret)
                for slot, version, (label, secret) in self.candidates(db, account)
                if label.startswith("专用 ")
            ]
        checked = 0
        for slot, version, secret in choices:
            try:
                client = genshin.Client(
                    cookies=self.vault.cipher().decrypt(secret).decode(),
                    region=genshin.Region.CHINESE,
                    lang="zh-cn",
                )
                await client.get_game_accounts()
            except InvalidCookies:
                self.block(account, slot, version, invalid=True)
            except Exception:
                continue
            else:
                with self.vault.store.connection(True) as db:
                    db.execute(
                        """DELETE FROM public_query_block
                        WHERE account=? AND slot=? AND version=? AND day=''""",
                        (account, slot, version),
                    )
            checked += 1
        return checked, len(choices)

    def settings(self, target: Target, cmd: str) -> str:
        with self.vault.store.connection(True) as db:
            if cmd.startswith("使用"):
                db.execute(
                    "INSERT OR REPLACE INTO public_query_settings VALUES(?,1)",
                    (target.account,),
                )
                return "已启用用户共享查询。愿意参与的用户可私聊发送 #共享查询CK。"
            if cmd.startswith("删除"):
                count = db.execute(
                    "DELETE FROM public_query_accounts WHERE account=?",
                    (target.account,),
                ).rowcount
                return f"已移除 {count} 个专用公共查询授权"
            db.execute("DELETE FROM public_query_opt_in WHERE owner=?", (target.owner,))
            if cmd.startswith("取消"):
                return "已取消共享查询授权"
            rows = db.execute(
                "SELECT uid,secret FROM accounts WHERE owner=? AND game='gs' AND region='cn'",
                (target.owner,),
            ).fetchall()
            if not rows:
                return "请先私聊绑定自己的国服原神账号"
            db.executemany(
                "INSERT INTO public_query_opt_in VALUES(?,?,?)",
                [
                    (target.owner, uid, hashlib.sha256(secret).hexdigest())
                    for uid, secret in rows
                ],
            )
            return "已允许用当前绑定查询公开战绩。随时可私聊发送 #取消共享查询CK。"

    def candidates(self, db, account: str) -> list:
        """Load current grants, grouping multiple roles from the same passport."""
        dedicated = db.execute(
            "SELECT uid,secret FROM public_query_accounts WHERE account=? ORDER BY uid",
            (account,),
        ).fetchall()
        candidates = [(f"专用 {uid}", secret) for uid, secret in dedicated]
        enabled = db.execute(
            "SELECT allow_users FROM public_query_settings WHERE account=?", (account,)
        ).fetchone()
        if enabled and enabled[0]:
            grants = db.execute(
                """SELECT a.uid,a.secret,p.version,s.fingerprint,s.status FROM public_query_opt_in p
                JOIN accounts a ON p.owner=a.owner AND p.uid=a.uid
                LEFT JOIN account_state s ON a.owner=s.owner AND a.game=s.game AND a.uid=s.uid
                WHERE a.game='gs' AND a.region='cn' AND json_extract(a.owner,'$[1]')=?
                ORDER BY a.uid,a.owner""",
                (account,),
            )
            candidates.extend(
                (f"共享 {uid}", secret)
                for uid, secret, version, fingerprint, status in grants
                if hashlib.sha256(secret).hexdigest() == version
                and not (version == fingerprint and status == "失效")
            )
        if not candidates:
            return []
        cipher = self.vault.cipher()
        key = self.vault.keyfile.read_bytes()
        result = []
        for label, secret in candidates:
            raw = cipher.decrypt(secret)
            passport = re.search(
                rb"(?:^|;\s*)(?:ltuid(?:_v2)?|account_id(?:_v2)?|ltmid_v2)=([^;\s]+)",
                raw,
            )
            identity = passport[1] if passport else raw
            slot = hmac.digest(key, identity, "sha256").hex()
            version = hmac.digest(key, raw, "sha256").hex()
            result.append((slot, version, (label, secret)))
        return result

    def block(self, account: str, slot: str, version: str, *, invalid: bool) -> None:
        with self.vault.store.connection(True) as db:
            db.execute(
                "INSERT OR IGNORE INTO public_query_block VALUES(?,?,?,?)",
                (
                    account,
                    slot,
                    version if invalid else "",
                    "" if invalid else query_day(),
                ),
            )

    def prune(self, account: str, *, reset: bool = False) -> None:
        today = query_day()
        with self.vault.store.connection(True) as db:
            db.execute(
                "DELETE FROM public_query_usage WHERE account=? AND (day <> ? OR ?)",
                (account, today, reset),
            )
            db.execute(
                "DELETE FROM public_query_block WHERE account=? AND day<>'' AND (day <> ? OR ?)",
                (account, today, reset),
            )

    def statistics(self, account: str) -> dict:
        day = query_day()
        with self.vault.store.connection() as db:
            choices = self.candidates(db, account)
            blocks = set(
                db.execute(
                    "SELECT slot,version,day FROM public_query_block WHERE account=?",
                    (account,),
                )
            )
            counts = dict(
                db.execute(
                    """SELECT slot,count(*) FROM public_query_usage
                WHERE account=? AND day=? GROUP BY slot""",
                    (account, day),
                )
            )
        slots = {}
        for slot, version, (label, _) in choices:
            used = counts.get(slot, 0)
            status = (
                "失效"
                if (slot, version, "") in blocks
                else (
                    "已达上限"
                    if (slot, "", day) in blocks or used > MAX_CANDIDATE_SCORE
                    else "可用"
                )
            )
            remaining = max(0, ESTIMATED_LIMIT - used) if status == "可用" else 0
            if slot not in slots or remaining > slots[slot]["remaining"]:
                slots[slot] = {
                    "source": label.split()[0],
                    "status": status,
                    "used": used,
                    "remaining": remaining,
                }
        return {
            "entries": list(slots.values()),
            "used": sum(counts.values()),
            "remaining": sum(slot["remaining"] for slot in slots.values()),
        }

    def client(self, target: Target, uid: str):
        """Select one explicitly shared credential for this public profile request."""
        import genshin

        try:
            return self.vault.client(target.owner, "gs", uid)
        except ValueError:
            pass
        if not UID.fullmatch(uid) or uid[:-8] not in {"1", "2", "3", "4", "5"}:
            raise ValueError("该服务器需使用本人绑定的账号查询")
        with self.vault.store.connection(True) as db:
            today = query_day()
            account = target.account
            choices = self.candidates(db, account)
            if not choices:
                raise ValueError(MISSING_GAME_AUTHORIZATION)
            blocks = {
                (slot, version, day)
                for slot, version, day in db.execute(
                    "SELECT slot,version,day FROM public_query_block WHERE account=?",
                    (account,),
                )
            }
            usage = {
                slot: (count, reused)
                for slot, count, reused in db.execute(
                    """SELECT slot,count(*),max(uid=?) FROM public_query_usage
                    WHERE account=? AND day=? GROUP BY slot""",
                    (uid, account, today),
                )
            }
            eligible = []
            for slot, version, (_, secret) in choices:
                if (slot, version, "") in blocks:
                    continue
                count, reused = usage.get(slot, (0, False))
                if reused or (
                    count <= MAX_CANDIDATE_SCORE and (slot, "", today) not in blocks
                ):
                    eligible.append((not reused, count, slot, version, secret))
            if not eligible:
                raise PublicQuotaError("暂无可用公共查询授权，可能已达今日上限")
            _, _, slot, version, selected = min(eligible, key=lambda entry: entry[:2])
            db.execute(
                "INSERT OR IGNORE INTO public_query_usage VALUES(?,?,?,?)",
                (account, today, slot, uid),
            )
        client = genshin.Client(
            cookies=self.vault.cipher().decrypt(selected).decode(),
            region=genshin.Region.CHINESE,
            game=genshin.Game.GENSHIN,
            uid=int(uid),
            lang="zh-cn",
        )
        return PublicClient(self, target, slot, version, client)
