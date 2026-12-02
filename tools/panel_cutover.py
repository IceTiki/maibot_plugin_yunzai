"""Generate a removable TRSS guard for exact public panel commands."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from yunzai.panel_pilot import panel_commands
from yunzai.panel_pilot import validate_panel_command as validate_panel_command


GUARD_FILENAME = "maibot_panel_cutover.js"
GUARD_NAME = "麦麦云崽面板试用"


def render_guard(account: str, group: str, command: str | list[str]) -> str:
    """Render a TRSS ESM plugin that skips only the nominated plain text messages."""
    if any(not re.fullmatch(r"[1-9][0-9]*", value) for value in (account, group)):
        raise ValueError("请指定正整数机器人 QQ 号和群号")
    commands = panel_commands([command] if isinstance(command, str) else command)
    literals = json.dumps([account, group, commands], ensure_ascii=False)
    name = json.dumps(GUARD_NAME, ensure_ascii=False)
    return f"""// Temporary guard. Install as plugins/example/{GUARD_FILENAME}.
const [account, group, commands] = {literals}

export default class MaiBotPanelCutover extends globalThis.plugin {{
  constructor () {{
    super({{ name: {name}, event: "message.group", priority: Number.MIN_SAFE_INTEGER }})
  }}

  accept (event) {{
    if (event.post_type !== "message" || event.message_type !== "group" ||
        String(event.self_id) !== account || String(event.group_id) !== group ||
        String(event.user_id) === account) return

    const segments = event.message
    if (!Array.isArray(segments) || segments.length === 0 ||
        !segments.every(segment => segment?.type === "text" && typeof segment.text === "string")) return

    if (commands.includes(segments.map(segment => segment.text).join(""))) return "return"
  }}
}}
"""


def main() -> None:
    """Write a new candidate without overwriting an existing guard."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="候选文件的现有输出目录")
    parser.add_argument("--account", required=True)
    parser.add_argument("--group", required=True)
    parser.add_argument("--command", required=True, action="append")
    args = parser.parse_args()
    try:
        guard = render_guard(args.account, args.group, args.command)
        with (args.directory / GUARD_FILENAME).open(
            "x", encoding="utf-8", newline="\n"
        ) as file:
            file.write(guard)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
