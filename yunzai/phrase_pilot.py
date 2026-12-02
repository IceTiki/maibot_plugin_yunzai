"""Exact, single-keyword frames for the optional group phrase trial."""

import os
import re
import time
from functools import partial
from pathlib import Path

from .transport import Target, segments

WORD = "示例测试词条"
CONTENT = "示例词条回声"
START = f"#添加{WORD}"
FINISH = f"#结束添加{WORD}"
DELETE = f"#删除{WORD}"
FRAMES = (START, CONTENT, FINISH, WORD, DELETE)

TOKEN = "demo0001"
GATE_PATH = Path("/run/maibot-yunzai-phrase/active")
MAX_EXPIRY = 1_000_000_000  # Expired example gate.


def gate_active(path: Path | None = None, now: float | None = None) -> bool:
    """Check the exact unexpired shared switch. Missing files are off."""
    try:
        with (path or GATE_PATH).open("rb") as gate:
            payload = gate.read(32)
    except OSError:
        return False
    match = re.fullmatch(TOKEN.encode("ascii") + rb" ([1-9][0-9]{9})\n", payload)
    if not match:
        return False
    expiry = int(match[1])
    return (time.time() if now is None else now) < expiry <= MAX_EXPIRY


def route(self, target: Target, event: dict) -> bool:
    user = self.config.phrase_pilot_user
    text = event.get("text")
    if not (
        user
        and target.user == user
        and target.group
        and target.account
        and target.account != user
        and target.account == os.getenv("YUNZAI_PANEL_PILOT_ACCOUNT")
        and target.group == os.getenv("YUNZAI_HELP_PILOT_GROUP")
        and self.allowed(target)
        and text in FRAMES
    ):
        return False
    message = event.get("message") or {}
    info = message.get("message_info") or {}
    extra = info.get("additional_config") or {}
    if message.get("is_notify") or extra.get("snowluma_onebot_text_only") is not True:
        return False
    parts = list(segments(message.get("raw_message") or message.get("message_segment")))
    values = []
    for part in parts:
        data = part.get("data")
        value = data.get("text") if isinstance(data, dict) else data
        if part.get("type") != "text" or not isinstance(value, str):
            return False
        values.append(value)
    if "".join(values) != text:
        return False

    if not gate_active():
        return False
    self.enqueue(target, partial(process, self, target, text, message, info, parts))
    return True


async def process(
    self, target: Target, text: str, message: dict, info: dict, parts: list[dict]
) -> None:
    if not gate_active():
        return

    def reply(value: str) -> bool:
        self.enqueue(target, partial(self.deliver, target, value))
        return True

    user = target.user
    tools = self.chat_tools
    if (
        user not in self.config.owners
        or not self.config.keyword_replies
        or not self.enabled_for(target, {"添加消息"})
    ):
        return reply("当前账号或群设置未启用词条试用。")
    draft_key, draft = tools.draft_entry(target)
    own_draft = (
        draft is not None
        and draft is self.phrase_pilot_draft
        and draft_key == target.conversation
        and draft.expires > time.monotonic()
    )
    if draft and not own_draft:
        return reply("当前有其他草稿，未处理试用消息。")
    if text == DELETE and own_draft:
        tools.finish_phrase(draft_key)
        self.phrase_pilot_draft = None
        return reply("本次试用添加已取消。")
    if text in (CONTENT, FINISH):
        if not own_draft:
            return reply("本次词条添加会话未打开，请先发送指定添加指令。")
        if text == CONTENT and draft.parts:
            return reply("已收到试用内容，请发送带词名的结束指令。")
    elif own_draft:
        return reply("请先完成本次词条添加，或用指定删除指令取消。")

    def exact_rows() -> list[int]:
        with self.game.store.connection() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT id FROM phrases WHERE account=? AND grp IN (?,'global') AND word=?",
                    (target.account, target.group, WORD),
                )
            ]

    if text == START and self.phrase_pilot_created:
        return reply("本次词条试用已完成添加。")
    if text == START or text == FINISH:
        if exact_rows():
            if own_draft:
                tools.finish_phrase(draft_key)
                self.phrase_pilot_draft = None
            return reply("发现同名词条，试用已停止。")
    expected_phrase_id = None
    expected_phrase_parts = None
    if text in (WORD, DELETE):
        rows = exact_rows()
        recorded = self.phrase_pilot_row
        if (
            len(rows) != 1
            or recorded is None
            or recorded[:3] != (target.owner, target.group, rows[0])
        ):
            return reply("本次试用未添加该词条，或词条已经删除。")
        expected_phrase_id, expected_phrase_parts = recorded[2:]

    def remember(row_id: int, parts: str) -> None:
        self.phrase_pilot_created = True
        self.phrase_pilot_row = target.owner, target.group, row_id, parts
        self.ctx.logger.info("phrase-pilot-created id=%s", row_id)

    handled = await tools.handle(
        self,
        target,
        text,
        parts,
        str(info.get("message_id") or message.get("message_id") or ""),
        phrase_finish=FINISH,
        exact_phrase=True,
        expected_phrase_id=expected_phrase_id,
        expected_phrase_parts=expected_phrase_parts,
        on_phrase_created=remember,
    )
    if text == START:
        self.phrase_pilot_draft = tools.drafts.get(target.conversation)
    elif text == FINISH:
        self.phrase_pilot_draft = None
    elif text == DELETE:
        self.phrase_pilot_row = None
    if not handled:
        reply("试用消息未完成，请重新发送。")
