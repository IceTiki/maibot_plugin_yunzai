from __future__ import annotations

import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from yunzai.calculator import CALCULATOR_API, profile_growth_view
from yunzai.media import MiaoView, calculate
from yunzai.transport import Target


class ProfileGrowthInventoryTests(unittest.TestCase):
    target = Target("qq", "bot", "12345", "", "", "")
    uid = "500000001"

    def setUp(self) -> None:
        self.client = SimpleNamespace(
            region=SimpleNamespace(value="cn"), request=AsyncMock()
        )
        self.vault = Mock()
        self.vault.uids.return_value = [self.uid]
        self.vault.client.return_value = self.client
        self.service = SimpleNamespace(
            vault=self.vault, calc=AsyncMock(side_effect=calculate)
        )
        timeout = patch("yunzai.calculator.asyncio.timeout", return_value=nullcontext())
        timeout.start()
        self.addCleanup(timeout.stop)

    def profile_view(
        self, uid: str, growth: dict, *, target: Target | None = None
    ) -> MiaoView:
        with self.assertRaises(StopIteration) as done:
            profile_growth_view(self.service, target or self.target, uid, growth).send(
                None
            )
        return done.exception.value

    def grow(self, text: str, **kwargs: Any) -> dict:
        return calculate("grow", text="#养成计算 " + text, **kwargs)

    def test_owned_character_request_converts_ascension_and_only_changed_skills(
        self,
    ) -> None:
        source = {
            "10000042": {
                "id": "10000042",
                "level": 40,
                "promote": 2,
                "talent": {"a": 1, "e": 2, "q": 1},
            }
        }
        growth = self.grow("刻晴 等级80+ 天赋1 4 1", uid=self.uid, avatars=source)
        self.client.request.side_effect = [
            {
                "list": [
                    {"group_id": 11, "max_level": 10},
                    {"group_id": 21, "max_level": 1},
                    {"group_id": "22", "max_level": 10},
                    {"group_id": 33, "max_level": 10},
                ]
            },
            {
                "has_user_info": True,
                "overall_consume": [
                    {"name": "摩拉", "lack_num": 4321},
                    {"name": "大英雄的经验", "lack_num": 12},
                    {"name": "最胜紫晶碎屑", "lack_num": 1},
                    {"name": "智识之冕", "lack_num": 0},
                ],
            },
        ]
        view = self.profile_view(self.uid, growth)
        self.vault.client.assert_called_once_with(self.target.owner, "gs", self.uid)
        first, second = self.client.request.await_args_list
        self.assertEqual(first.args[0], CALCULATOR_API + "v1/avatarSkill/list")
        self.assertEqual(second.args[0], CALCULATOR_API + "v3/batch_compute")
        self.assertFalse(first.kwargs["allow_redirects"])
        self.assertFalse(second.kwargs["allow_redirects"])
        self.assertEqual(
            second.kwargs["data"],
            {
                "items": [
                    {
                        "avatar_id": 10000042,
                        "avatar_level_current": 41,
                        "avatar_level_target": 81,
                        "skill_list": [
                            {"id": 22, "level_current": 2, "level_target": 4}
                        ],
                    }
                ],
                "uid": self.uid,
                "region": "cn_qd01",
                "lang": "zh-cn",
            },
        )
        result = view.values["data"]
        self.assertEqual(
            [item["label"] for item in result["lack"]["items"]],
            ["最胜紫晶碎屑", "大英雄的经验", "摩拉"],
        )
        self.assertEqual(result["moraTotal"], "4,321")
        self.assertTrue(result["moraLack"])

    def test_weapon_does_not_fetch_skills_or_replace_the_local_total(self) -> None:
        growth = self.grow("雾切 50-80+")
        self.client.request.return_value = {
            "has_user_info": True,
            "overall_consume": [{"name": "摩拉", "lack_num": 0}],
        }
        view = self.profile_view(self.uid, growth)
        self.client.request.assert_awaited_once()
        self.assertEqual(
            self.client.request.await_args.kwargs["data"]["items"],
            [{"weapon": {"id": 11509, "level_current": 50, "level_target": 81}}],
        )
        result = view.values["data"]
        self.assertEqual(result["lack"]["items"], [])
        self.assertEqual(result["moraTotal"], "592,718")

    def test_other_uid_and_delegated_identity_do_not_use_authorization(self) -> None:
        for uid, target in [
            ("100000009", self.target),
            (self.uid, Target("qq", "bot", "12345", "", "", "", data_user="54321")),
        ]:
            with self.subTest(uid=uid, delegate=target.data_user):
                growth = {"notice": []}
                self.assertEqual(
                    self.profile_view(uid, growth, target=target).values["data"], growth
                )
                self.vault.client.assert_not_called()
        self.client.request.assert_not_awaited()

    def test_overseas_or_missing_inventory_keeps_local_output(self) -> None:
        overseas = "800000001"
        self.vault.uids.return_value = [self.uid, overseas]
        growth = self.grow("雾切 80")
        self.profile_view(overseas, growth)
        self.vault.client.assert_not_called()
        self.assertIn("国际服", growth["notice"][0])

        self.client.request.return_value = {
            "overall_consume": [],
            "has_user_info": False,
        }
        self.profile_view(self.uid, growth)
        self.assertIn("未返回背包数据", growth["notice"][0])
        self.assertNotIn("lack", growth)

        self.client.request.side_effect = TimeoutError()
        self.profile_view(self.uid, growth)
        self.assertIn("请求失败", growth["notice"][0])
        self.assertNotIn("lack", growth)
