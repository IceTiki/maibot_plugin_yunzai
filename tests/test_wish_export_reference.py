"""Run the pinned Yunzai exporter against read-only native wish pool files."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from migrate import MigrationStore
from yunzai.game import export_wishes
from yunzai.store import Store, UID

REFERENCE_SHA256 = {
    "10d47badc66e9e8851d8c4969455b5f660e6cda79386264cfaf6373b9f1baed2",
    # Installed variant of 0290a17 with the same getAllList implementation.
    "2444124d270fdd419ea138956f84deb0cccd23af76d0daaaf4a436f8d5165a86",
}
RUN_REFERENCE = r"""
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { createRequire } from 'node:module'

const require = createRequire(path.resolve('engine/package.json'))
const { source, game, uids, code } = JSON.parse(fs.readFileSync(0, 'utf8'))
const approved = new Set()
const guardedFs = {
  existsSync: file => approved.has(file) && fs.existsSync(file),
  readFileSync(file, encoding) {
    if (!approved.has(file) || fs.lstatSync(file).isSymbolicLink()) {
      throw new Error('File outside reference pool set')
    }
    return fs.readFileSync(file, encoding)
  }
}
const isolated = {
  base: class { constructor(e) { this.e = e } },
  fs: guardedFs,
  lodash: require('lodash'),
  moment: require('moment')
}
vm.runInNewContext(code.replace(/^import .+$/gm, '')
  .replace('export default class ExportLog', 'globalThis.ExportLog = class ExportLog'),
  isolated)
const exporter = new isolated.ExportLog({ game, isSr: game === 'sr', user_id: '0' })
exporter.path = source + '/'
const pools = exporter.pool(game).map(pool => String(pool.type))
const results = uids.map(uid => {
  approved.clear()
  for (const pool of pools) approved.add(source + '/' + uid + '/' + pool + '.json')
  exporter.uid = uid
  try {
    return exporter.getAllList().list
  } catch {
    return null
  }
})
process.stdout.write(JSON.stringify({ pools, results }))
"""


def _reference_lists(source: Path, game: str, uids: list[str]) -> dict:
    ref = Path(os.environ["GENSHIN_REFERENCE"]) / "model" / "exportLog.js"
    code = ref.read_text(encoding="utf-8")
    if hashlib.sha256(code.encode()).hexdigest() not in REFERENCE_SHA256:
        raise ValueError("Unexpected reference revision")
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", RUN_REFERENCE],
        input=json.dumps(
            dict(source=source.as_posix(), game=game, uids=uids, code=code)
        ),
        encoding="utf-8",
        capture_output=True,
        cwd=ROOT,
        env={**os.environ, "TZ": "Asia/Shanghai"},
        timeout=120,
        check=True,
    )
    return json.loads(completed.stdout)


def _row_keys(rows: list[dict], game: str, include_item_id: bool = False) -> Counter:
    fields = ("id", "time", "gacha_type", "name", "rank_type", "item_type")
    if game == "gs":
        fields += ("uigf_gacha_type",)
    if include_item_id:
        fields += ("item_id",)
    return Counter(tuple(str(row.get(field) or "") for field in fields) for row in rows)


def _compare_account(source: Path, game: str) -> dict[str, int]:
    section = {"gs": "hk4e", "sr": "hkrpg"}[game]
    source = source.resolve(strict=True)
    uids = sorted(
        folder.name
        for folder in source.iterdir()
        if UID.fullmatch(folder.name) and not folder.is_symlink() and folder.is_dir()
    )
    reference = _reference_lists(source, game, uids)
    counts = dict(
        uids=len(uids),
        original_rows=0,
        independent_rows=0,
        differing_uids=0,
        differing_rows=0,
        differing_item_ids=0,
        failed_uids=0,
    )
    with TemporaryDirectory() as directory:
        store = Store(Path(directory) / "comparison.sqlite")
        for uid, original in zip(uids, reference["results"], strict=True):
            if original is None:
                counts["failed_uids"] += 1
                continue
            counts["original_rows"] += len(original)
            try:
                pools = {}
                for pool in reference["pools"]:
                    file = source / uid / f"{pool}.json"
                    if file.is_symlink():
                        raise ValueError("Linked pool")
                    if file.is_file():
                        pools[pool] = json.loads(file.read_bytes())
                if original:
                    with store.connection(write=True) as db:
                        MigrationStore(store, db).import_pulls(
                            "comparison", game, {"gachaLog": pools, "uid": uid}
                        )
                rows = store.records("comparison", game, uid)
                independent = export_wishes(game, uid, rows, "导出记录v4").data[
                    section
                ][0]["list"]
            except Exception:
                counts["failed_uids"] += 1
                continue
            counts["independent_rows"] += len(independent)
            before = _row_keys(original, game)
            after = _row_keys(independent, game)
            different = max((before - after).total(), (after - before).total())
            before_ids = _row_keys(
                [row for row in original if row.get("item_id")], game, True
            )
            after_ids = _row_keys(independent, game, True)
            item_differences = (before_ids - after_ids).total()
            counts["differing_rows"] += different
            counts["differing_item_ids"] += item_differences
            counts["differing_uids"] += bool(different or item_differences)
    return counts


def compare_account(source: Path, game: str) -> dict[str, int]:
    """Compare one native account directory and return only aggregate counts."""
    try:
        return _compare_account(source, game)
    except Exception:
        raise RuntimeError("无法完成固定版抽卡导出对照") from None


@unittest.skipUnless(os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset")
class WishExportReferenceTests(unittest.TestCase):
    def test_both_games_and_same_second_across_pools(self):
        time = "2025-01-02 03:04:05"
        first = dict(
            time=time,
            name="Synthetic item",
            item_id="101",
            rank_type="3",
            item_type="Synthetic type",
        )
        with TemporaryDirectory() as directory:
            for game, main, second, offset in (
                ("gs", "301", "302", "400"),
                ("sr", "11", "22", "11"),
            ):
                with self.subTest(game=game):
                    source = Path(directory) / game
                    account = source / "123456789"
                    account.mkdir(parents=True)
                    records = {
                        main: [
                            dict(first, gacha_type=offset, id="1760000000000"),
                            dict(first, gacha_type=main),
                        ],
                        second: [
                            dict(first, gacha_type=second, id="1760000001000000001"),
                            dict(first, gacha_type=second),
                        ],
                        "999": ["ignored"],
                    }
                    for pool, rows in records.items():
                        (account / f"{pool}.json").write_text(
                            json.dumps(rows), encoding="utf-8"
                        )
                    self.assertEqual(
                        compare_account(source, game),
                        dict(
                            uids=1,
                            original_rows=4,
                            independent_rows=4,
                            differing_uids=0,
                            differing_rows=0,
                            differing_item_ids=0,
                            failed_uids=0,
                        ),
                    )

    def test_invalid_pool_is_counted_without_disclosing_contents(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)
            account = source / "123456789"
            account.mkdir()
            (account / "301.json").write_text("synthetic secret", encoding="utf-8")
            result = compare_account(source, "gs")
        self.assertEqual(result["uids"], 1)
        self.assertEqual(result["failed_uids"], 1)
        self.assertEqual(result["original_rows"], 0)
        self.assertNotIn("synthetic secret", json.dumps(result))


if __name__ == "__main__":
    if "--source" not in sys.argv:
        unittest.main()
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("--source", type=Path, required=True)
        parser.add_argument("--game", choices=("gs", "sr"), required=True)
        args = parser.parse_args()
        try:
            result = compare_account(args.source, args.game)
        except RuntimeError:
            print("无法完成固定版抽卡导出对照", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result))
        sys.exit(bool(result["failed_uids"] or result["differing_uids"]))
