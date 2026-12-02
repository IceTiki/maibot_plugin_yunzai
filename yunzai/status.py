"""Daily QQ message counters and the TRSS status command."""

from __future__ import annotations

import json
import platform
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .diary import CN
from .media import ROOT
from .store import Store
from .transport import ForwardText, Target

PATTERN = r"(?:状态|统计)(?:\s*(?:用户|群|机器人|消息|日期)\s*[^\s#]{1,24})*"
SELECTOR = re.compile(r"(用户|群|机器人|日期|消息)\s*([^\s]+)")
SCOPES = {"机器人": "account", "用户": "user", "群": "grp"}


@dataclass(frozen=True)
class StatusReport(ForwardText):
    notice: str = ""


def _periods(today: date, value: str) -> tuple[list[str], str]:
    if value:
        digits = re.sub(r"[^0-9]", "", value)
        if len(digits) == 2:
            return [f"{today:%Y-%m}-{digits}"], ""
        if len(digits) == 4:
            return [f"{today.year:04}-{digits[:2]}-{digits[2:]}"], ""
        if len(digits) == 8:
            return [f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"], ""
        return [], f"日期格式错误：{digits}"
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(3)]
    anchor = today - timedelta(days=3)
    return [*days, f"{anchor:%Y-%m}", f"{anchor:%Y}", ""], ""


def _duration(seconds: float) -> str:
    total = max(0, int(seconds * 1000))
    parts = []
    for size, unit in (
        (86_400_000, "天"),
        (3_600_000, "时"),
        (60_000, "分"),
        (1000, "秒"),
        (1, "毫秒"),
    ):
        amount, total = divmod(total, size)
        if amount:
            parts.append(f"{amount}{unit}")
    return "".join(parts) or "0秒"


def _memory() -> float | None:
    try:
        import psutil
    except ImportError:
        pass
    else:
        try:
            return psutil.Process().memory_info().rss / 1024**2
        except (OSError, psutil.Error):
            pass
    try:
        text = Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^VmRSS:\s*(\d+)", text, re.M)
    return int(match[1]) / 1024 if match else None


def _version() -> str:
    try:
        return str(json.loads((ROOT / "_manifest.json").read_text("utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return ""


def create_history_table(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS legacy_status_days(
           account TEXT,day TEXT,received INTEGER,sent INTEGER,
           PRIMARY KEY(account,day))"""
    )


def import_history(store: Store, account: str, snapshot: dict) -> int:
    """Keep the greatest observed cumulative value for each old bot and day."""
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("version") != 1
        or not re.fullmatch(r"[1-9][0-9]*", account)
        or snapshot.get("account") != account
        or not isinstance(snapshot.get("days"), dict)
    ):
        raise ValueError("状态快照格式错误或机器人账号不一致")

    def day_key(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
        ):
            raise ValueError("状态快照日期格式错误")
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()

    before = day_key(snapshot.get("before"))
    rows = []
    for day, counts in snapshot["days"].items():
        if (
            day_key(day) >= before
            or not isinstance(counts, dict)
            or set(counts) != {"received", "sent"}
            or any(
                type(n) is not int or not 0 <= n <= 2**63 - 1 for n in counts.values()
            )
        ):
            raise ValueError("状态快照计数或日期越界")
        rows.append((account, day, counts["received"], counts["sent"]))
    with store.connection(True) as db:
        create_history_table(db)
        return db.executemany(
            """INSERT INTO legacy_status_days VALUES(?,?,?,?)
            ON CONFLICT(account,day) DO UPDATE SET
              received=MAX(received,excluded.received),sent=MAX(sent,excluded.sent)
            WHERE excluded.received>received OR excluded.sent>sent""",
            rows,
        ).rowcount


class Status:
    def __init__(self, store: Store):
        self.store = store
        self.started = time.monotonic()
        self.load_time: float | None = None
        self.observed: dict[str, float] = {}
        with store.connection(True) as db:
            create_history_table(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS message_counts(account TEXT,day TEXT,
                       user TEXT,grp TEXT,kind TEXT,received INTEGER,sent INTEGER,
                       PRIMARY KEY(account,day,user,grp,kind))"""
            )

    def record(self, target: Target, direction: str, kinds: list[str]) -> None:
        """Keep only counters for normalized segment types."""
        if target.account:
            self.observed.setdefault(target.account, time.monotonic())
        day = datetime.now(CN).strftime("%Y-%m-%d")
        counts = Counter(
            k
            for k in kinds
            if k
            in {
                "text",
                "image",
                "face",
                "emoji",
                "reply",
                "at",
                "file",
                "record",
                "video",
                "forward",
                "voice",
            }
        )
        counts["msg"] = 1
        with self.store.connection(True) as db:
            db.executemany(
                """INSERT INTO message_counts VALUES(?,?,?,?,?,?,?)
                           ON CONFLICT(account,day,user,grp,kind) DO UPDATE SET
                           received=received+excluded.received,sent=sent+excluded.sent""",
                [
                    (
                        target.account,
                        day,
                        target.user,
                        target.group,
                        k,
                        n if direction == "receive" else 0,
                        n if direction == "send" else 0,
                    )
                    for k, n in counts.items()
                ],
            )

    @staticmethod
    def _counts(
        db, account: str, kind: str, period: str, name: str, identity: str
    ) -> tuple[int, int]:
        where = "account=? AND kind=? AND day LIKE ?"
        args = [account, kind, period + "%"]
        if name in SCOPES:
            where += f" AND {SCOPES[name]}=?"
            args.append(identity)
        if name in {"用户量", "群量"}:
            dimension = "user" if name == "用户量" else "grp"
            result = (
                f"COUNT(DISTINCT CASE WHEN received>0 AND {dimension}<>'' THEN {dimension} END),"
                f"COUNT(DISTINCT CASE WHEN sent>0 AND {dimension}<>'' THEN {dimension} END)"
            )
        else:
            result = "COALESCE(SUM(received),0),COALESCE(SUM(sent),0)"
        return db.execute(
            f"SELECT {result} FROM message_counts WHERE {where}", args
        ).fetchone()

    def _statistics(self, target: Target, opts: dict, periods: list[str]) -> str:
        kind = opts.get("消息", "msg")
        heading = f"{opts['消息']} 消息统计" if "消息" in opts else "消息统计"
        scopes = [(name, opts[name]) for name in SCOPES if name in opts]
        blocks = [heading]
        if not scopes:
            blocks = []
            scopes = [
                (heading, ""),
                ("用户量", ""),
                ("群量", ""),
                ("机器人", target.account),
                ("用户", target.user),
                ("群", target.group),
            ]
        with self.store.connection() as db:
            db.execute("BEGIN")
            for name, identity in scopes:
                if name in SCOPES and not identity:
                    continue
                lines = [f"{name} {identity}" if identity else name]
                history = (
                    db.execute(
                        "SELECT day,received,sent FROM legacy_status_days WHERE account=?",
                        (target.account,),
                    ).fetchall()
                    if name == "机器人" and identity == target.account and kind == "msg"
                    else []
                )
                for prefix in periods:
                    received, sent = self._counts(
                        db, target.account, kind, prefix, name, identity
                    )
                    label = (
                        f"{prefix} {'-' * (11 - len(prefix))}"
                        if prefix
                        else "总计 -------"
                    )
                    line = f"{label} 收 {received} 发 {sent}"
                    matching = [row for row in history if row[0].startswith(prefix)]
                    if matching:
                        old_received = sum(row[1] for row in matching)
                        old_sent = sum(row[2] for row in matching)
                        line += f"（旧端事件 {old_received}，发送尝试 {old_sent}）"
                    lines.append(line)
                blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def report(self, target: Target, text: str, owner: bool) -> str | ForwardText:
        opts = dict(SELECTOR.findall(text)) if owner else {"用户": target.user}
        if not owner:
            if target.group:
                opts["群"] = target.group
        periods, error = _periods(datetime.now(CN).date(), opts.get("日期", ""))
        report = self._statistics(target, opts, periods) if not error else ""
        if not owner:
            return report
        now = time.monotonic()
        version = _version()
        name = "麦麦云崽" + (f" v{version}" if version else "")
        memory = _memory()
        memory_text = f"{memory:.2f}MB" if memory is not None else "宿主未提供"
        host = f"{platform.system()} {platform.machine()} Python {platform.python_version()}"
        info = (
            f"—— {name} ——\n插件运行时间：{_duration(now - self.started)}\n"
            f"宿主进程内存：{memory_text}\n系统版本：{host}"
        )
        observed = self.observed.get(target.account)
        account = "账号在线时长\n适配器未提供登录时刻"
        if observed is not None:
            account += (
                f"\n本插件首次观察至今：{_duration(now - observed)} {target.account}"
            )
        load = (
            f"{_duration(self.load_time)} {name}"
            if self.load_time is not None
            else "本插件加载用时不可用"
        )
        return StatusReport(
            "状态统计",
            (
                "\n\n".join(filter(None, (info, account, report))),
                "插件加载用时\n" + load,
            ),
            error,
        )
