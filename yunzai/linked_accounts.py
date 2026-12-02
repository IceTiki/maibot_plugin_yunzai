"""Two-party opt-in for sharing read-only game queries between QQ accounts."""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import replace

from .diary import PATTERN as DIARY_PATTERN
from .tarot import PATTERN as TAROT_PATTERN
from .store import Store
from .transport import Target

NOUN = r"(?:用户|账户|账号)"
PATTERN = rf"(?:(?:接受)?绑定[主子]?{NOUN}(?:\[\d{{5,12}}\]){{0,2}}|(?:删除绑定|取消绑定|解除绑定|解绑|删除|取消)[主子]{NOUN})"
SHARED_QUERIES = "UID、便笺、战绩、札记和面板"


class LinkedAccounts:
    def __init__(self, store: Store):
        self.store = store
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS linked_accounts(account TEXT,child TEXT,
                       parent TEXT,expires INTEGER,PRIMARY KEY(account,child))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS account_challenges(account TEXT,parent TEXT,
                       child TEXT,proof TEXT,expires INTEGER,PRIMARY KEY(account,parent))"""
            )

    def command(self, target: Target, cmd: str) -> str:
        if target.group:
            return "请在机器人私聊中进行主子账号绑定或解绑。"
        now, account, user = int(time.time()), target.account, target.user
        with self.store.connection(True) as db:
            db.execute("DELETE FROM account_challenges WHERE expires <= ?", (now,))
            db.execute("DELETE FROM linked_accounts WHERE expires <= ?", (now,))
            if re.match("删除|取消|解除|解绑", cmd):
                column = "parent" if "子" in cmd else "child"
                count = db.execute(
                    f"DELETE FROM linked_accounts WHERE account=? AND {column}=?",
                    (account, user),
                ).rowcount
                db.execute(
                    f"DELETE FROM account_challenges WHERE account=? AND {column}=?",
                    (account, user),
                )
                if "子" in cmd:
                    return (
                        f"已删除{count}个子用户..."
                        if count
                        else "当前用户没有子用户，通过【#绑定用户】可绑定子用户..."
                    )
                return (
                    "已经解除与主用户的绑定..."
                    if count
                    else "当前用户没有主用户，在主用户中通过【#绑定用户】可进行绑定..."
                )
            ids = re.findall(r"\[(\d+)\]", cmd)
            current = db.execute(
                "SELECT parent FROM linked_accounts WHERE account=? AND child=?",
                (account, user),
            ).fetchone()
            if not ids:
                if current:
                    return "当前账户已有绑定的主账户，请使用主账户发起绑定..."
                return (
                    f"将此账号作为【主用户】。绑定一年，子用户可查询你的{SHARED_QUERIES}。"
                    "\n请只绑定自己的账号。"
                    f"\n请切换至自己的子账号，私聊发送：\n#绑定主用户[{user}]"
                )
            parent = ids[0]
            if len(ids) == 1:
                if current:
                    if current[0] == parent:
                        return "当前账户已完成绑定..."
                    return "账号已有其他主子绑定，请先解绑。"
                if user == parent:
                    return "请切换到需要绑定的子用户并发送绑定命令..."
                token = str(secrets.randbelow(900000000) + 100000000)
                proof = hashlib.sha256(token.encode()).hexdigest()
                db.execute(
                    "INSERT OR REPLACE INTO account_challenges VALUES(?,?,?,?,?)",
                    (account, parent, user, proof, now + 300),
                )
                return (
                    f"此账号将作为子用户，绑定至主用户:{parent}。可查询主用户的{SHARED_QUERIES}。"
                    f"\n请在5分钟内，使用主账号私聊发送：\n#接受绑定子用户[{parent}][{token}]"
                )
            if user != parent:
                return "请切换到主用户并发送接受绑定的命令..."
            row = db.execute(
                "SELECT child,proof FROM account_challenges WHERE account=? AND parent=?",
                (account, user),
            ).fetchone()
            db.execute(
                "DELETE FROM account_challenges WHERE account=? AND parent=?",
                (account, user),
            )
            if not row or not secrets.compare_digest(
                row[1], hashlib.sha256(ids[1].encode()).hexdigest()
            ):
                return "校验失败，请发送【#绑定用户】重新开始绑定流程"
            child = row[0]
            conflict = db.execute(
                """SELECT 1 FROM linked_accounts WHERE account=? AND
                                 (child=? OR parent=? OR (child=? AND parent!=?))""",
                (account, parent, child, child, parent),
            ).fetchone()
            if conflict:
                return "账号已有其他主子绑定，请先解绑。"
            db.execute(
                "INSERT OR REPLACE INTO linked_accounts VALUES(?,?,?,?)",
                (account, child, parent, now + 365 * 86400),
            )
            return (
                f"绑定成功，有效期一年。子用户可查询主用户的{SHARED_QUERIES}。"
                "\n请只接受自己账号的绑定。主用户可用【#解绑子用户】撤销，"
                "子用户可用【#解绑主用户】退出。"
            )

    def is_current(self, target: Target) -> bool:
        """Check whether the selected delegated owner can still serve the sender."""
        return not target.data_user or self._parent(target) == target.data_user

    def _parent(self, target: Target) -> str:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT parent FROM linked_accounts WHERE account=? AND child=? AND expires>?",
                (target.account, target.user, int(time.time())),
            ).fetchone()
        return row[0] if row else ""

    def for_query(self, target: Target, family: str, cmd: str) -> Target:
        """Resolve the data owner without changing the sender or recipient."""
        allowed = (
            (
                family == "account"
                and (
                    re.fullmatch(r"(?i)(?:我的)?uid|体力|树脂|查询体力|电量", cmd)
                    or re.fullmatch(DIARY_PATTERN, cmd)
                )
            )
            or (
                family == "chronicle"
                and not re.fullmatch(TAROT_PATTERN, cmd)
                and not re.search(
                    r"兑换码使用|cdk-u|交换|换牌|互换|生日|留影|圣牌|卡片收集", cmd
                )
            )
            or (
                family == "profile"
                and not re.search(
                    r"删除|换|刷新|更新|加载|敌人|怪物|获取游戏角色详情", cmd
                )
            )
        )
        if not allowed:
            return target
        parent = self._parent(target)
        return replace(target, data_user=parent) if parent else target
