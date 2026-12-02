"""Offline replays of the pinned panel replacement rules."""

from copy import deepcopy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yunzai.game import Game
from yunzai.media import MiaoView
from yunzai.store import Store
from yunzai.transport import Target


FIXTURES = Path(__file__).with_name("fixtures")


class ProfileChangeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "game.sqlite3")
        self.game = Game(self.store)
        self.target = Target("qq", "bot", "100", "500", "fixture", "")
        self.gs = json.loads((FIXTURES / "keqing.json").read_bytes())
        self.sr = json.loads((FIXTURES / "hysilens.json").read_bytes())

    def save(self, game, uid, avatar):
        self.store.save_avatars(game, uid, {str(avatar["id"]): avatar})

    async def test_genshin_uid_donors_keep_original_snapshots_and_damage_number(self):
        base_uid = "600000001"
        donor_uid = "600000002"
        donor = deepcopy(self.gs)
        donor["artis"]["1"]["level"] = 17
        donor["artis"]["2"]["level"] = 18
        donor["weapon"].update(level=80, affix=3)
        self.save("gs", base_uid, self.gs)
        self.save("gs", donor_uid, donor)
        command = f"UID:{base_uid}刻晴伤害12换UID：{donor_uid}刻晴花+毛换UID:{donor_uid}刻晴武器"
        spec = await self.game.parse_profile_change("gs", command)
        self.assertEqual(spec["change"]["arti1"]["uid"], donor_uid)
        self.assertEqual(spec["change"]["arti2"]["uid"], donor_uid)
        with self.assertRaisesRegex(ValueError, "刻晴最多只支持4种伤害计算"):
            await self.game.profile(self.target, "gs", command, change_spec=spec)
        view = await self.game.profile(self.target, "gs", command.replace("伤害12", "伤害2"))
        self.assertIsInstance(view, MiaoView)
        self.assertEqual((view.mode, view.values["index"]), ("dmg", 2))
        self.assertEqual(view.values["uid"], base_uid)
        row = view.values["avatar"]
        self.assertEqual(row["weapon"]["affix"], 3)
        self.assertEqual(row["weapon"]["level"], 80)
        self.assertEqual(row["artis"]["1"]["level"], 17)
        self.assertEqual(row["artis"]["2"]["level"], 18)
        self.assertEqual(row["artis"]["3"]["level"], self.gs["artis"]["3"]["level"])
        self.assertEqual(
            self.store.avatars("gs", base_uid)[str(self.gs["id"])], self.gs
        )
        self.assertEqual(self.store.avatars("gs", donor_uid)[str(donor["id"])], donor)

    async def test_starrail_relic_view_combines_donor_slots_and_trace_changes(self):
        base_uid, donor_uid = "600000001", "600000002"
        self.store.bind(self.target.owner, "sr", base_uid)
        donor = deepcopy(self.sr)
        donor["id"] = 1005
        donor["artis"]["1"]["level"] = 12
        donor["artis"]["5"]["level"] = 11
        self.save("sr", base_uid, self.sr)
        self.save("sr", donor_uid, donor)
        result = await self.game.profile(
            self.target, "sr", f"海瑟音遗器换{donor_uid}卡芙卡头+球换6魂满行迹"
        )
        self.assertEqual(result.mode, "artis")
        avatar = result.values["avatar"]
        self.assertEqual(avatar["cons"], 6)
        self.assertEqual(avatar["artis"]["1"]["level"], 12)
        self.assertEqual(avatar["artis"]["5"]["level"], 11)
        self.assertGreater(len(avatar["trees"]), 10)
        self.assertEqual(
            self.store.avatars("sr", base_uid)[str(self.sr["id"])], self.sr
        )

    async def test_traveler_and_trailblazer_use_saved_gender_and_element(self):
        uid = "600000003"
        traveler = {**self.gs, "id": 10000007, "elem": "geo"}
        trailblazer = {
            **self.sr,
            "id": 8002,
            "weapon": {**self.sr["weapon"], "name": "无可取代的东西"},
        }
        self.save("gs", uid, traveler)
        self.save("sr", uid, trailblazer)
        self.store.bind(self.target.owner, "gs", uid)
        self.store.bind(self.target.owner, "sr", uid)

        before = await self.game.profile(self.target, "gs", "旅行者面板换零命")
        self.assertEqual(
            (before.values["avatar"]["id"], before.values["avatar"]["elem"]),
            (10000007, "geo"),
        )
        self.assertEqual(before.values["avatar"]["level"], traveler["level"])
        after = await self.game.profile(self.target, "gs", "旅行者面板换风元素")
        self.assertEqual(after.values["avatar"]["elem"], "anemo")
        self.assertEqual(after.values["avatar"]["level"], traveler["level"])
        result = await self.game.profile(self.target, "sr", "毁灭开拓者面板换零魂")
        self.assertEqual(result.values["avatar"]["id"], 8002)
        self.assertEqual(result.values["avatar"]["weapon"]["id"], "23002")
        self.assertEqual(self.store.avatars("gs", uid)["10000007"], traveler)

    async def test_change_resolves_group_uid_without_reading_or_creating_credentials(
        self,
    ):
        own_uid, peer_uid, card_uid = "600000001", "600000002", "600000003"
        peer = Target("qq", "bot", "200", "500", "fixture", "")
        self.store.bind(peer.owner, "gs", peer_uid)
        for uid in (own_uid, peer_uid, card_uid):
            self.save("gs", uid, self.gs)
        cmd = "刻晴面板换0命"
        spec = await self.game.parse_profile_change("gs", cmd)
        with patch.object(
            self.game.vault,
            "client",
            side_effect=AssertionError("credentials must stay offline"),
        ):
            from_card = await self.game.profile(
                self.target, "gs", cmd, change_spec=spec, sender_card=f"玩家 {card_uid}"
            )
            self.assertEqual(from_card.values["uid"], card_uid)
            self.assertEqual(self.store.bindings(self.target.owner, "gs"), [])
            self.store.bind(self.target.owner, "gs", own_uid)
            own = await self.game.profile(
                self.target, "gs", cmd, change_spec=spec, sender_card=f"玩家 {card_uid}"
            )
            self.assertEqual(own.values["uid"], own_uid)
            mentioned = await self.game.profile(
                self.target, "gs", cmd, change_spec=spec, mentioned_user="200"
            )
            self.assertEqual(mentioned.values["uid"], peer_uid)
            explicit = await self.game.profile(
                self.target, "gs", card_uid + cmd, mentioned_user="200"
            )
            self.assertEqual(explicit.values["uid"], card_uid)
            missing = await self.game.profile(
                self.target, "gs", cmd, mentioned_user="201"
            )
            self.assertEqual(missing, "对方尚未绑定该游戏的UID")
        self.assertIsNone(
            await self.game.parse_profile_change("gs", "刻晴面板换今天吃什么")
        )
        self.assertIsNone(await self.game.parse_profile_change("gs", "今天想换菜单"))
        self.assertIsNone(
            await self.game.parse_profile_change("gs", "刻晴面板换不存在的角色专武")
        )
