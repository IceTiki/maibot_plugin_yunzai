"""Compare stored builds with the original Miao models without printing player records."""

from __future__ import annotations

import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def evaluate(command: list[str], cwd: Path, data: Any, marker: str = "") -> Any:
    """Run a local model process and read its JSON result."""
    proc = subprocess.run(
        command,
        cwd=cwd,
        input=json.dumps(data).encode(),
        capture_output=True,
        timeout=240,
    )
    if proc.returncode:
        raise RuntimeError(f"计算进程退出码 {proc.returncode}")
    text = proc.stdout.decode("utf8")
    if marker:
        if marker not in text:
            raise RuntimeError("原版没有返回数值结果")
        text = text.rsplit(marker, 1)[1]
    return json.loads(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference", type=Path, required=True, help="完整旧云崽部署目录"
    )
    parser.add_argument("--game", choices=("gs", "sr"), required=True)
    parser.add_argument(
        "snapshots", type=Path, nargs="+", help="PlayerData 快照或独立角色 JSON"
    )
    args = parser.parse_args()
    rows = []
    for file in args.snapshots:
        record = json.loads(file.read_bytes())
        if isinstance(record, list):
            rows.extend(record)
        elif "avatars" in record:
            rows.extend(record["avatars"].values())
        else:
            rows.append(record)
    baseline = evaluate(
        ["node", str(ROOT / "tools/reference-panel.mjs"), args.game],
        args.reference,
        rows,
        "REFERENCE_RESULT=",
    )
    if len(baseline) != len(rows):
        raise RuntimeError("原版结果数量与输入不一致")
    pairs = [(row, expect) for row, expect in zip(rows, baseline) if expect is not None]

    def compare(pair: tuple[dict, dict]) -> tuple[str, list[str]]:
        avatar, expect = pair
        request = {
            "operation": "panel",
            "game": args.game,
            "avatar": avatar,
            "enemyLv": 103 if args.game == "gs" else 80,
        }
        actual = evaluate(["node", str(ROOT / "engine/run.mjs")], ROOT, request)[
            "result"
        ]
        return expect["name"], sorted(
            k for k in expect.keys() | actual.keys() if expect.get(k) != actual.get(k)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        different = [(name, keys) for name, keys in pool.map(compare, pairs) if keys]
    print(
        json.dumps(
            {
                "输入": len(rows),
                "完整配装": len(pairs),
                "一致": len(pairs) - len(different),
                "伤害行": sum(len(r["damage"]) for _, r in pairs),
                "差异字段": different,
            },
            ensure_ascii=False,
        )
    )
    return int(not pairs or bool(different))


if __name__ == "__main__":
    raise SystemExit(main())
