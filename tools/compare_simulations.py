"""Replay the pinned genshin lottery methods against identical random inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yunzai.simulation import DATA, draw_one

SOURCE_SHA = "6f8168f4d740e5f9847879794096d0f05e86b6d3867db7b6350d62169fe1d5f9"


def compare(source: Path, batches: int) -> None:
    """Compare ordered draws and counters after every ten wishes in each pool."""
    code = source.read_text("utf8")
    if hashlib.sha256(code.encode()).hexdigest() != SOURCE_SHA:
        raise ValueError("参考文件与固定的 genshin 版本不一致")
    # Keep the original class and methods intact. Supply only its host dependencies.
    code = code[code.index("export default class GachaData") :].replace(
        "export default class", "class", 1
    )
    banner = DATA["pools"][0]
    setup = """
import fs from 'node:fs'
import lodash from 'lodash'
const input = JSON.parse(fs.readFileSync(0,'utf8'))
const base = class {}
const gsCfg = {getdefSet:()=>[input.banner]}
let tape, pos
const fraction = () => tape[pos++]
lodash.random = (a,b) => a + Math.floor(fraction() * (b-a+1))
lodash.sample = items => items[Math.floor(fraction() * items.length)]
"""
    replay = """
GachaData.getImg = () => ''
const output = []
for (const scenario of input.scenarios) {
  const g = Object.create(GachaData.prototype)
  Object.assign(g,{type:scenario.type,role2:scenario.second,ele:input.elements,
    def:{...input.defaults,chance5:60,chanceW5:70,chance4:510,wai:50}})
  await g.getPool()
  g.user = {[g.type]:{num5:0,num4:0,isUp5:0,isUp4:0,type:1,lifeNum:0},
    today:{star:[],num:0,weaponNum:0},week:{num:0}}
  for (const batch of scenario.tapes) {
    tape=batch; pos=0; g.res=[]; g.fiveHave=[]; g.fourHave=[]
    const rows=g.lottery(false).map(r=>[r.index,r.star,r.type,r.name,r.num??0,
      r.rand??0,!!r.isBigUP,!!r.isBing,!!r.have])
    const p=g.user[g.type]
    output.push([rows,[p.num5,p.num4,!!p.isUp5,!!p.isUp4,
      g.type==='weapon'?p.lifeNum:0,g.user.week.num],pos])
  }
}
process.stdout.write(JSON.stringify(output))
"""
    generator = random.Random(72655)
    scenarios, expected = [], []
    for bucket, second in [
        ("role", False),
        ("role", True),
        ("weapon", False),
        ("permanent", False),
    ]:
        pool = {"pity": 0, "pity4": 0, "up5": False, "up4": False, "path": 0, "fate": 0}
        state = {"stars": [], "fives": 0}
        tapes = []
        five = banner["weapon5" if bucket == "weapon" else "up5_2" if second else "up5"]
        four = banner["weapon4" if bucket == "weapon" else "up4"]
        for _ in range(batches):
            tape = [generator.random() for _ in range(85)]
            tapes.append(tape)
            values = iter(tape)

            def integer(lo, hi):
                return lo + int(next(values) * (hi - lo + 1))

            def choose(items):
                return items[integer(0, len(items) - 1)]

            drawn = []
            seen = set()
            with patch("yunzai.simulation.random.randint", integer), patch(
                "yunzai.simulation.random.choice", choose
            ):
                for i in range(1, 11):
                    r = draw_one(
                        bucket, pool, state, five, four, i, first_banner=banner["up5"]
                    )
                    duplicate = r["star"] >= 4 and r["name"] in seen
                    seen.add(r["name"])
                    drawn.append(
                        [
                            i,
                            r["star"],
                            r["type"],
                            r["name"],
                            r.get("num", 0),
                            r.get("rand", 0),
                            r["isBigUP"],
                            r["isBing"],
                            duplicate,
                        ]
                    )
            drawn.sort(key=lambda r: (-r[1], r[2], r[-1], r[0]))
            expected.append(
                [
                    drawn,
                    [
                        pool["pity"],
                        pool["pity4"],
                        pool["up5"],
                        pool["up4"],
                        pool["fate"],
                        state["fives"],
                    ],
                    len(tape) - len(list(values)),
                ]
            )
        scenarios.append({"type": bucket, "second": second, "tapes": tapes})
    run = subprocess.run(
        ["node", "--input-type=module", "-e", setup + code + replay],
        cwd=ROOT / "engine",
        input=json.dumps(
            {
                "scenarios": scenarios,
                "defaults": DATA["defaults"],
                "elements": DATA["elements"],
                "banner": banner,
            }
        ).encode(),
        capture_output=True,
        check=True,
    )
    actual = json.loads(run.stdout)
    if len(actual) != len(expected):
        raise ValueError("参考结果批次数量不一致")
    for i, (original, native) in enumerate(zip(actual, expected)):
        if original != native:
            raise ValueError(f"第 {i+1} 组十连与旧版不一致")
    print(f"{len(actual)} 组十连、{len(actual)*10} 项抽取及逐组保底状态均一致")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="genshin/model/gachaData.js")
    parser.add_argument("--batches", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.batches <= 1000:
        parser.error("每池回放批次须为 1 至 1000")
    compare(args.source, args.batches)
