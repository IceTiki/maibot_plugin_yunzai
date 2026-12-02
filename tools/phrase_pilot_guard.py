"""Generate the removable pre-context guard for the scoped phrase trial."""

import argparse
import json
from pathlib import PurePosixPath
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from yunzai.phrase_pilot import FRAMES, MAX_EXPIRY, TOKEN

GUARD_FILENAME = "maibot_phrase_pilot.js"


def render_guard(
    account: str, group: str, user: str,
    gate_path: str = "/app/data/.maibot-yunzai-phrase/active",
) -> str:
    """Return an exact-message guard that runs before the old draft context."""
    if any(not re.fullmatch(r"[1-9][0-9]*", value) for value in (account, group, user)):
        raise ValueError("请指定正整数机器人 QQ 号、群号及操作人 QQ 号")
    if account == user:
        raise ValueError("操作人不能是机器人")
    if not PurePosixPath(gate_path).is_absolute():
        raise ValueError("闸门路径必须是绝对路径")
    literals = json.dumps([account, group, user, FRAMES, gate_path], ensure_ascii=False)
    return rf"""// Temporary guard. Install as plugins/example/{GUARD_FILENAME}.
import {{ closeSync, openSync, readSync }} from "node:fs"
const [account, group, user, frames, gatePath] = {literals}

function active () {{
  try {{
    const fd = openSync(gatePath, "r")
    try {{
      const buffer = Buffer.alloc(32)
      const text = buffer.subarray(0, readSync(fd, buffer)).toString("latin1")
      const expiry = /^{TOKEN} ([1-9][0-9]{{9}})\n$(?![\s\S])/.exec(text)
      return expiry && Number(expiry[1]) <= {MAX_EXPIRY} && Date.now() < Number(expiry[1]) * 1000
    }} finally {{
      closeSync(fd)
    }}
  }} catch {{
    return false
  }}
}}

export default class MaiBotPhrasePilot extends globalThis.plugin {{
  constructor () {{
    super({{ name: "麦麦词条试用", event: "message.group", priority: Number.MIN_SAFE_INTEGER }})
  }}

  getContext (type, isGroup) {{
    if (type || isGroup) return
    const event = this.e
    if (!event || event.post_type !== "message" || event.message_type !== "group" ||
        String(event.self_id) !== account || String(event.group_id) !== group ||
        String(event.user_id) !== user) return

    const segments = event.message
    if (!Array.isArray(segments) || !segments.length ||
        !segments.every(segment => segment?.type === "text" && typeof segment.text === "string")) return

    if (frames.includes(segments.map(segment => segment.text).join("")) && active()) return {{ interceptPhrasePilot: true }}
  }}

  interceptPhrasePilot () {{
    return true
  }}
}}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--account", required=True)
    parser.add_argument("--group", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--gate-path", default="/app/data/.maibot-yunzai-phrase/active")
    args = parser.parse_args()
    try:
        guard = render_guard(args.account, args.group, args.user, args.gate_path)
        with (args.directory / GUARD_FILENAME).open(
            "x", encoding="utf-8", newline="\n"
        ) as file:
            file.write(guard)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
