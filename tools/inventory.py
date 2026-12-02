"""Inventory the pinned applications, including non-command entry points."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

SCALAR = r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\x60[^\x60]*\x60|/(?:\\.|[^/\n])+/[a-z]*)'
FIELD = re.compile(r"^\s*(reg|rule|yzRule|event|cron|check)\s*:\s*(.+?)(?:,\s*)?$")
METHOD = re.compile(r"^\s*fnc:\s*[\"']([^\"']+)")
MIAO = re.compile(r"^  (\w+): \{")


def scan(root: Path) -> list[dict]:
    entries = []
    folders = [("miao", root / "miao" / "apps"), ("genshin", root / "genshin" / "apps")]
    folders.extend(
        ("trss/" + name, root / "trss" / "plugins" / name)
        for name in ["system", "other", "example"]
    )
    for family, folder in folders:
        for path in sorted(folder.glob("*.js")):
            lines = path.read_text(encoding="utf-8").splitlines()
            miao_method = ""
            for i, line in enumerate(lines):
                match = MIAO.match(line)
                if match:
                    miao_method = match[1]
                field = FIELD.match(line)
                if field:
                    kind, value = field.groups()
                    if value in {"[", "{"}:
                        continue
                    indent = len(line) - len(line.lstrip())
                    start, end = i, i + 1
                    while (
                        start
                        and lines[start - 1].strip()
                        and len(lines[start - 1]) - len(lines[start - 1].lstrip())
                        >= indent
                    ):
                        start -= 1
                    while (
                        end < len(lines)
                        and lines[end].strip()
                        and len(lines[end]) - len(lines[end].lstrip()) >= indent
                    ):
                        end += 1
                    fields = {}
                    for sibling in lines[start:end]:
                        prop = re.match(
                            r"^\s*(fnc|fn|permission|yzCheck|event|name|describe|desc):\s*(.*?)\s*,?$",
                            sibling,
                        )
                        if prop:
                            fields[prop[1]] = prop[2].strip("\"'")
                    if kind == "event" and value.strip("\"'") == "message":
                        continue
                    method = miao_method if family == "miao" else ""
                    if kind == "reg":
                        for l in lines[i + 1 : i + 7]:
                            if re.match(r"\s*(?:reg:|})", l):
                                break
                            m = METHOD.match(l)
                            if m:
                                method = m[1]
                                break
                    entries.append(
                        dict(
                            module=family + "/" + path.stem,
                            kind=kind,
                            rule=value,
                            handler=method
                            or fields.get("fnc")
                            or fields.get("fn")
                            or ("accept" if kind == "event" else ""),
                            callback=fields.get("fnc") or fields.get("fn", ""),
                            permission=fields.get("permission", "处理器内判断"),
                            condition=(
                                fields.get("yzCheck", "") if kind == "yzRule" else ""
                            ),
                            event=(
                                fields.get("event", "message")
                                if kind in {"reg", "rule", "yzRule"}
                                else ""
                            ),
                            description=fields.get("describe")
                            or fields.get("desc")
                            or fields.get("name", ""),
                            line=i + 1,
                        )
                    )
                if "setContext(" in line and not line.lstrip().startswith(("//", "*")):
                    entries.append(
                        dict(
                            module=family + "/" + path.stem,
                            kind="context",
                            rule=line.strip(),
                            handler=(
                                re.search(r"setContext\([\"']([^\"']+)", line)[1]
                                if re.search(r"setContext\([\"']([^\"']+)", line)
                                else ""
                            ),
                            line=i + 1,
                        )
                    )
    return entries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", type=Path, help="Parent of trss, miao and genshin checkouts"
    )
    args = parser.parse_args()
    data = scan(args.source)
    path = Path(__file__).resolve().parents[1] / "docs" / "upstream-entries.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(len(data), "declarations")
