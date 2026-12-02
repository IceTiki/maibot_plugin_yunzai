"""Exercise the public showcase adapters through the Node worker."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"


@unittest.skipUnless(
    shutil.which("node") and (ENGINE / "runtime" / "REVISION").exists(),
    "The Node calculator runtime is required",
)
class ShowcaseNormalizationTests(unittest.TestCase):
    def run_worker(self, operation, **kwargs):
        process = subprocess.run(
            ["node", str(ENGINE / "run.mjs")],
            input=json.dumps({"operation": operation, **kwargs}),
            encoding="utf-8",
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)["result"]

    def normalize(self, provider, game, payload):
        return self.run_worker(
            "normalizeShowcase",
            provider=provider,
            game=game,
            uid="123456789",
            payload=payload,
        )

    def test_collection_header_uses_public_fields_and_preferred_roster_values(self):
        fixture = ROOT / "tests" / "fixtures" / "keqing.json"
        script = """
import fs from 'node:fs'
for (const part of ['artifact', 'character', 'material', 'weapon']) {
  await import('./engine/runtime/resources/meta-gs/' + part + '/index.js')
}
const { collectionView } = await import('./engine/collection-view.mjs')
const avatar = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'))
const input = {
  game: 'gs', uid: '123456789', mode: 'roster', avatars: { [avatar.id]: avatar },
  header: { name: 'Public nickname', sign: 'Public bio', level: 60, face: 10000037 }
}
const normal = collectionView(input).face
const official = collectionView({ ...input, index: { role: { nickname: 'Official nickname' } } }).face
const empty = collectionView({ ...input, header: {} }).face
await new Promise(resolve => process.stdout.write(JSON.stringify([normal, official, empty]), resolve))
process.exit(0)
"""
        process = subprocess.run(
            ["node", "--input-type=module", "-e", script, str(fixture)],
            cwd=ROOT,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        normal, official, empty = json.loads(process.stdout)
        self.assertEqual(
            (normal["name"], normal["sign"], normal["level"]),
            ("Public nickname", "Public bio", 60),
        )
        self.assertEqual(
            (official["name"], official["level"]), ("Official nickname", 60)
        )
        self.assertNotEqual(normal["face"], empty["face"])
        self.assertEqual(empty["name"], "#123456789")

    def test_enka_compatible_sources_preserve_equipment_and_source(self):
        payload = {
            "playerInfo": {
                "nickname": "Fixture",
                "signature": "Hello",
                "level": 60,
                "worldLevel": 9,
                "nameCardID": 210001,
                "profilePicture": {"avatarID": 10000042},
                "token": "fixture-secret",
            },
            "ttl": 456,
            "avatarInfoList": [
                {
                    "avatarId": 10000042,
                    "propMap": {"4001": {"val": "90"}, "1002": {"val": "6"}},
                    "fetterInfo": {"expLevel": 10},
                    "skillLevelMap": {"10421": 10, "10422": 9, "10425": 8},
                    "equipList": [
                        {
                            "itemId": 11509,
                            "flat": {"itemType": "ITEM_WEAPON"},
                            "weapon": {"level": 90, "promoteLevel": 6},
                        },
                        {
                            "itemId": 79540,
                            "flat": {"equipType": "EQUIP_BRACER", "rankLevel": 5},
                            "reliquary": {
                                "level": 21,
                                "mainPropId": 14001,
                                "appendPropIdList": [501242, 501033, 501204, 501224],
                            },
                        },
                    ],
                }
            ],
        }
        for provider in ("enka", "mgg", "hutao"):
            with self.subTest(provider=provider):
                result = self.normalize(provider, "gs", payload)
                self.assertEqual(result["ttl"], 456)
                self.assertEqual(
                    result["header"],
                    {
                        "name": "Fixture",
                        "sign": "Hello",
                        "level": 60,
                        "word": 9,
                        "card": 210001,
                        "face": 10000042,
                    },
                )
                avatar = result["avatars"]["10000042"]
                self.assertEqual(avatar["_source"], provider)
                self.assertEqual(avatar["talent"], {"a": 10, "e": 9, "q": 8})
                self.assertEqual(avatar["weapon"]["name"], "雾切之回光")
                self.assertEqual(avatar["artis"]["1"]["mainId"], 14001)
                self.assertTrue(
                    self.run_worker("profileReady", game="gs", avatar=avatar)
                )

    def test_starrail_sources_merge_support_and_display_characters(self):
        row = {
            "avatarId": 1410,
            "level": 80,
            "promotion": 6,
            "rank": 2,
            "equipment": {"tid": 21001, "id": 21001, "level": 80, "rank": 3},
            "skillTreeList": [{"pointId": 1410001, "level": 6}],
            "behaviorList": [{"id": 1410001, "level": 6}],
        }
        assist = {**row, "level": 70}
        for provider, source, payload in (
            (
                "homo",
                "homo",
                {
                    "detailInfo": {
                        "assistAvatarList": [assist],
                        "avatarDetailList": [row],
                    }
                },
            ),
            (
                "enkaHSR",
                "EnkaHSR",
                {
                    "detailInfo": {
                        "assistAvatarDetail": assist,
                        "avatarDetailList": [row],
                    },
                    "ttl": 320,
                },
            ),
            (
                "avocado",
                "avocado.wiki",
                {"playerDetailInfo": {"assistAvatar": assist, "displayAvatars": [row]}},
            ),
        ):
            with self.subTest(provider=provider):
                result = self.normalize(provider, "sr", payload)
                self.assertEqual(result["ttl"], payload.get("ttl", 60))
                avatar = result["avatars"]["1410"]
                self.assertEqual(avatar["_source"], source)
                self.assertEqual(avatar["level"], 80)
                self.assertEqual(avatar["talent"]["a"], 6)
                self.assertEqual(int(avatar["weapon"]["id"]), 21001)

    def test_miao_converts_numeric_talent_ids_for_both_games(self):
        for game, filename, talent in (
            ("gs", "keqing.json", {"10421": 10, "10422": 10, "10425": 10}),
            ("sr", "hysilens.json", {"1410001": 6, "1410002": 9, "1410003": 9}),
        ):
            with self.subTest(game=game):
                avatar = json.loads(
                    (ROOT / "tests" / "fixtures" / filename).read_bytes()
                )
                avatar["talent"] = talent
                payload = {
                    "status": 0,
                    "version": 2,
                    "data": {
                        "avatars": [avatar],
                        "name": "Miao player",
                        "sign": "",
                        "info": {"another": "private-ish"},
                        "token": "fixture-secret",
                    },
                }
                result = self.normalize("miao", game, payload)
                self.assertEqual(result["ttl"], 60)
                self.assertEqual(result["header"], {"name": "Miao player"})
                row = result["avatars"][str(avatar["id"])]
                self.assertEqual(row["_source"], "miao")
                self.assertEqual(row["talent"]["a"], next(iter(talent.values())))

    def test_empty_and_failed_responses_preserve_worker_protocol(self):
        for provider, game, payload, error, ttl in (
            ("mgg", "gs", {"playerInfo": {}}, "empty", 300),
            ("enka", "gs", {"error": "upstream failure"}, "error", 60),
            ("homo", "sr", {"detailInfo": {}}, "empty", 300),
            ("miao", "sr", {"status": 0}, "empty", 300),
            ("miao", "gs", {"status": 1, "msg": "upstream failure"}, "error", 60),
        ):
            with self.subTest(provider=provider, game=game):
                self.assertEqual(
                    self.normalize(provider, game, payload),
                    {"avatars": {}, "ttl": ttl, "error": error},
                )
