"""Exercise the fixed theater providers and source-specific caches offline."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from yunzai import theater


class TheaterSourcesTests(unittest.TestCase):
    month = "202407"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def test_bwiki_parses_the_selected_issue_and_omits_bosses(self) -> None:
        article = theater.BWIKI_ORIGIN + "/ys/first"
        listing_html = """
            <a href="/ys/outside">Outside</a>
            <h2><span id="每期详情">每期详情</span></h2>
            <div><a href="/ys/first">一期</a><a href="/ys/first">重复</a>
              <a href="/ys/ignored?action=edit">编辑</a>
              <a href="/ys/second">二期</a></div>
        """
        article_html = """
            <h2 id="限定元素">限定元素</h2>
            <p><img alt="卡牌UI-元素-火.png" /><img alt="其它.png"></p>
            <h2><span id="开幕角色">开幕角色</span></h2>
            <p><a><b>刻晴</b></a></p>
            <h2><span id="特邀角色">特邀角色</span></h2>
            <p><a>琴</a></p>
            <h2 id="首领关卡怪物">怪物</h2><p><a>无关</a></p>
        """
        fixtures = {
            theater.BWIKI_PAGE: listing_html.encode(),
            article: article_html.encode(),
        }
        with patch.object(theater, "read", side_effect=fixtures.__getitem__) as read:
            self.assertEqual(
                theater.season(self.directory, self.month, 2),
                {
                    "initial": [10000042],
                    "invite": [10000003],
                    "elements": ["pyro"],
                    "bosses": [],
                },
            )
            self.assertEqual(
                [call.args[0] for call in read.call_args_list], list(fixtures)
            )

    def test_bwiki_does_not_fetch_external_links(self) -> None:
        listing = '<h2 id="每期详情"></h2><div><a href="//outside.invalid/x"></a></div>'
        with patch.object(theater, "read", return_value=listing.encode()) as read:
            with self.assertRaisesRegex(ValueError, "BWiki"):
                theater.season(self.directory, self.month, 2)
            read.assert_called_once_with(theater.BWIKI_PAGE)

    def test_hakush_data_and_most_difficult_bosses(self) -> None:
        raw = {
            "AvatarConfig": {
                "BuffAvatarList": [{"Id": 10000042}],
                "InviteAvatarList": [10000003],
                "ElementList": [0, 5],
            },
            "DifficultyConfig": {
                "normal": {"Room": {}},
                "hard": {"Room": {"6": {"MonsterPreviewList": [{"Name": "替身首领"}]}}},
            },
        }
        with patch.object(
            theater, "read", side_effect=(b"[{}, {}]", json.dumps(raw).encode())
        ) as read:
            self.assertEqual(
                theater.season(self.directory, "202408", 3),
                {
                    "initial": [10000042],
                    "invite": [10000003],
                    "elements": ["electro"],
                    "bosses": ["第六幕：替身首领"],
                },
            )
            self.assertEqual(
                [call.args[0] for call in read.call_args_list],
                [
                    "https://api.hakush.in/gi/data/rolecombat.json",
                    "https://api.hakush.in/gi/data/zh/rolecombat/4.json",
                ],
            )

    def test_homdgcat_parses_declarations_without_running_javascript(self) -> None:
        fixture = {
            "_overall": [
                {
                    "Initial": [{"ID": 42}],
                    "Invitation": [{"ID": 3}],
                    "Elem": ["Wind"],
                    "Chambers": [[{}, {}, {"Configs": [123], "Time": 60}]],
                }
            ],
            "_mp": {"123": [456]},
            "_mons": {"456": {"Name": "<color>替身首领</color>"}},
        }
        script = ";".join(
            f"var {key} = {json.dumps(value)}" for key, value in fixture.items()
        )
        with patch.object(theater, "read", return_value=script.encode()) as read:
            self.assertEqual(
                theater.season(self.directory, self.month, 1),
                {
                    "initial": [10000042],
                    "invite": [10000003],
                    "elements": ["anemo"],
                    "bosses": ["第三幕：替身首领（60）"],
                },
            )
            read.assert_called_once_with("https://homdgcat.wiki/gi/CH/maze.js")

    def test_nanoka_default_parses_manifest_and_hard_rooms(self) -> None:
        fixtures = {
            "https://static.nanoka.cc/manifest.json": {"gi": {"latest": "fixture"}},
            "https://static.nanoka.cc/gi/fixture/rolecombat.json": {"3": {}},
            "https://static.nanoka.cc/gi/fixture/zh/rolecombat/3.json": {
                "avatar_config": {
                    "buff_avatar_list": [{"id": 10000042}],
                    "invite_avatar_list": [10000003],
                    "element_list": [0, 7],
                },
                "difficulty_config": {
                    "normal": {},
                    "hard": {
                        "hard_room": {
                            "4": {"monster_preview_list": [{"name": "替身圣牌"}]}
                        }
                    },
                },
            },
        }
        with patch.object(
            theater, "read", side_effect=lambda url: json.dumps(fixtures[url]).encode()
        ) as read:
            self.assertEqual(
                theater.season(self.directory, self.month),
                {
                    "initial": [10000042],
                    "invite": [10000003],
                    "elements": ["anemo"],
                    "bosses": ["圣牌挑战 I：替身圣牌"],
                },
            )
            self.assertEqual(
                [call.args[0] for call in read.call_args_list], list(fixtures)
            )

    def test_default_and_selected_sources_use_different_caches(self) -> None:
        rule = {
            "initial": [10000042],
            "invite": [10000003],
            "elements": ["electro"],
            "bosses": [],
        }
        alternate = {**rule, "elements": ["pyro"]}
        (self.directory / f"{self.month}.json").write_text(json.dumps(rule))
        with (
            patch.object(theater, "nanoka", return_value=rule) as default,
            patch.object(theater, "homdgcat", return_value=alternate) as other,
            patch.object(theater, "hakush", side_effect=OSError("synthetic")),
        ):
            self.assertEqual(theater.season(self.directory, self.month), rule)
            self.assertEqual(theater.season(self.directory, self.month, 1), alternate)
            self.assertEqual(theater.season(self.directory, self.month), rule)
            with self.assertRaisesRegex(ValueError, "hakush.in"):
                theater.season(self.directory, self.month, 3)
            default.assert_called_once_with(0)
            other.assert_called_once_with(0)
        stale = self.directory / "1" / f"{self.month}.json"
        old = time.time() - 100000
        os.utime(stale, (old, old))
        with patch.object(
            theater, "homdgcat", side_effect=OSError("synthetic")
        ) as read:
            self.assertEqual(theater.season(self.directory, self.month, 1), alternate)
            read.assert_called_once_with(0)
        with self.assertRaisesRegex(ValueError, "1 至 4"):
            theater.season(self.directory, self.month, 5)

    def test_source_range_and_missing_rows_are_distinct(self) -> None:
        with patch.object(theater, "read", side_effect=OSError("private details")):
            with self.assertRaisesRegex(
                theater.TheaterError, "^请求 hakush.in 数据库出错$"
            ):
                theater.season(self.directory, self.month, 3)
        with patch.object(theater, "read", return_value=b'{"3": {}, "4": {}}') as read:
            with self.assertRaisesRegex(theater.TheaterError, "202407 - 202408"):
                theater.season(self.directory, "202409", 3)
            read.assert_called_once()
        with patch.object(
            theater, "read", side_effect=(b'{"3": {}}', b'{"AvatarConfig": {}}')
        ):
            with self.assertRaisesRegex(
                theater.TheaterError, "未获取到开幕角色、特邀角色、限制元素"
            ):
                theater.season(self.directory, self.month, 3)
