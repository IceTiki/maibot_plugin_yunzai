"""Offline fixtures for the two official livestream code discovery routes."""

from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from yunzai.exchange import codes, get
from yunzai.transport import ForwardText


STAMP = int(datetime(2026, 1, 31, 16, 30, tzinfo=timezone.utc).timestamp())
CONTENT = (
    r"{\"link\":\"https:\/\/webstatic.mihoyo.com\/bbs\/event\/live\/"
    r"index.html?foo=1&act_id=SampleA1&bar=2\"}"
)
POSTS = {
    "list": [
        None,
        {"post": True},
        {"post": {"post": {"created_at": "unknown", "structured_content": CONTENT}}},
        {"post": {"post": {"created_at": STAMP, "structured_content": CONTENT}}},
    ]
}
NAV = {
    "navigator": [
        {"name": "活动一览", "app_path": "?act_id=WrongA1"},
        {"name": "前瞻特别节目", "app_path": None},
        {"name": "前瞻特别节目", "app_path": "/live?foo=1&act_id=NavB2"},
    ]
}
LIVE = {"live": {"title": "脱敏特别节目", "remain": "0", "code_ver": "sample-1"}}
ITEMS = {
    "code_list": [
        None,
        {"code": "", "to_get_time": None},
        {"code": "CODEONE", "to_get_time": str(STAMP)},
        {"code": "CODETWO"},
    ]
}


class ExchangeLookupTests(unittest.TestCase):
    games = (
        ("gs", "前瞻兑换码", "2", "75276539", "2-6 12:00:00", "02-04 12:00:00"),
        ("gs", "崩铁直播兑换码", "6", "80823548", "2-2 23:59:59", "02-02 23:59:59"),
        ("gs", "崩坏3兑换码", "1", "73565430", "2-6 23:59:59", "02-02 23:59:59"),
        ("zzz", "兑换码", "8", "152039148", "2-2 23:59:59", "02-03 23:59:59"),
    )

    def assert_forward(self, result, deadline):
        title = "脱敏特别节目-直播兑换码"
        self.assertEqual(
            result,
            ForwardText(
                title, (title, f"兑换码过期时间: \n{deadline}", "CODEONE", "CODETWO")
            ),
        )

    def test_post_source_uses_each_games_publication_deadline(self):
        for game, cmd, _, uid, deadline, _ in self.games:
            with (
                self.subTest(cmd=cmd),
                patch("yunzai.exchange.get", side_effect=[POSTS, LIVE, ITEMS]) as fetch,
                patch("yunzai.exchange.time.time", return_value=STAMP),
            ):
                self.assert_forward(codes(game, cmd), "2026-" + deadline)
                first, index, refresh = fetch.call_args_list
                self.assertEqual(parse_qs(urlsplit(first.args[0]).query)["uid"], [uid])
                self.assertEqual(index.args[1], "SampleA1")
                self.assertEqual(refresh.args[1], "SampleA1")
                self.assertEqual(
                    parse_qs(urlsplit(refresh.args[0]).query),
                    {"version": ["sample-1"], "time": [str(STAMP)]},
                )

    def test_post_http_failure_uses_navigation_and_first_valid_code_time(self):
        for game, cmd, gid, _, _, deadline in self.games:
            error = HTTPError("https://example.invalid", 503, "Fixture", {}, None)
            with (
                self.subTest(cmd=cmd),
                patch(
                    "yunzai.exchange.get", side_effect=[error, NAV, LIVE, ITEMS]
                ) as fetch,
            ):
                self.assert_forward(codes(game, cmd), "2026-" + deadline)
                nav, index, refresh = fetch.call_args_list[1:]
                self.assertEqual(parse_qs(urlsplit(nav.args[0]).query)["gids"], [gid])
                self.assertEqual(index.args[1], "NavB2")
                self.assertEqual(refresh.args[1], "NavB2")

    def test_unavailable_payloads_do_not_raise_or_send_empty_forwards(self):
        for packets, expected, requests in (
            ([ValueError(), {"navigator": False}], "暂未获取到当期前瞻直播活动", 2),
            ([POSTS, OSError()], "暂未获取到直播兑换码", 2),
            (
                [POSTS, {"live": {"title": "预告", "remain": "5"}}],
                "暂无预告直播兑换码",
                2,
            ),
            ([POSTS, {"live": {"title": "预告"}}], "暂无预告直播兑换码", 2),
            (
                [POSTS, LIVE, {"code_list": [{"code": ""}, None]}],
                "暂无脱敏特别节目直播兑换码",
                3,
            ),
        ):
            with (
                self.subTest(expected=expected),
                patch("yunzai.exchange.get", side_effect=packets) as fetch,
            ):
                self.assertEqual(codes("gs", "兑换码"), expected)
                self.assertEqual(fetch.call_count, requests)

    def test_codes_without_backup_timestamp_are_still_available(self):
        with patch(
            "yunzai.exchange.get",
            side_effect=[
                {},
                NAV,
                LIVE,
                {"code_list": [{"code": "CODEONE"}, {"code": "CODETWO"}]},
            ],
        ):
            self.assert_forward(codes("gs", "兑换码"), "暂未获取")

    def test_official_packet_type_checks_and_activity_header(self):
        with patch("yunzai.exchange.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.read.return_value = b'{"retcode":0,"data":{"ok":true}}'
            self.assertEqual(
                get("https://example.invalid/fixture", "TestA1"), {"ok": True}
            )
            self.assertEqual(
                open_url.call_args.args[0].get_header("X-rpc-act_id"), "TestA1"
            )
            for packet in (
                b"[]",
                b'{"retcode":0,"data":[]}',
                b'{"retcode":-1,"data":{}}',
            ):
                response.read.return_value = packet
                self.assertEqual(get("https://example.invalid/fixture"), {})
