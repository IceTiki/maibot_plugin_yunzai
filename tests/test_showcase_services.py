"""Offline tests for showcase service matching and secret-safe HTTPS requests."""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler, addinfourl, build_opener
from unittest.mock import AsyncMock, Mock, patch

from yunzai import showcase


QQ = "123456789"
TOKEN = "fake_" + "u" * 27
CN_UID = "123456789"
OVERSEAS_UID = "1812345678"


class ShowcaseServiceTests(unittest.TestCase):
    def test_snapshot_backfills_public_header_and_can_be_deleted(self) -> None:
        from migrate import migrate
        from yunzai.store import Store

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot"
            player = snapshot / "PlayerData" / "gs" / f"{CN_UID}.json"
            player.parent.mkdir(parents=True)
            avatar = {"10000042": {"id": 10000042}}
            player.write_text(
                json.dumps(
                    {
                        "name": "Old nickname",
                        "sign": "Legacy signature",
                        "token": "ignore",
                        "avatars": avatar,
                    }
                ),
                encoding="utf-8",
            )
            path = root / "stored.sqlite"
            store = Store(path)
            migrate(snapshot, "90001", store)
            store.save_avatars(
                "gs", CN_UID, avatar, header={"name": "Current nickname"}
            )
            migrate(snapshot, "90001", store)
            self.assertEqual(
                Store(path).player_header("gs", CN_UID),
                {"name": "Current nickname", "sign": "Legacy signature"},
            )
            with store.connection(True) as db:
                db.execute("DELETE FROM avatars WHERE game=? AND uid=?", ("gs", CN_UID))
            self.assertEqual(store.player_header("gs", CN_UID), {})

    def test_default_regions_and_manual_selection(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            for prefix in ("1", "2", "3", "4", "5"):
                with self.subTest(prefix=prefix):
                    uid = prefix + "12345678"
                    self.assertEqual(showcase.provider_for("gs", uid), "mgg")
                    self.assertEqual(showcase.provider_for("sr", uid), "homo")
            for prefix in ("6", "7", "8", "9", "18"):
                with self.subTest(prefix=prefix):
                    uid = prefix + "12345678"
                    self.assertEqual(showcase.provider_for("gs", uid), "enka")
                    self.assertEqual(showcase.provider_for("sr", uid), "homo")
            self.assertEqual(showcase.provider_for("gs", "512345678", "234"), "mgg")
            self.assertEqual(showcase.provider_for("gs", OVERSEAS_UID, "234"), "hutao")
            self.assertEqual(showcase.provider_for("gs", OVERSEAS_UID, "43"), "hutao")
            self.assertEqual(showcase.provider_for("sr", "512345678", "234"), "avocado")
            self.assertEqual(
                showcase.provider_for("sr", OVERSEAS_UID, "234"), "enkaHSR"
            )
            self.assertEqual(showcase.provider_for("gs", OVERSEAS_UID, "1"), "enka")

    def test_token_only_enables_automatic_and_miao(self) -> None:
        values = {"YUNZAI_MIAO_API_QQ": QQ, "YUNZAI_MIAO_API_TOKEN": TOKEN}
        with patch.dict("os.environ", values, clear=True):
            self.assertEqual(showcase.provider_for("gs", CN_UID), "miao")
            self.assertEqual(showcase.provider_for("sr", OVERSEAS_UID, "1"), "miao")
            self.assertEqual(showcase.provider_for("sr", OVERSEAS_UID, "4"), "enkaHSR")
        for invalid in (
            {**values, "YUNZAI_MIAO_API_QQ": "bad-qq"},
            {**values, "YUNZAI_MIAO_API_TOKEN": "test" + "x" * 28},
            {**values, "YUNZAI_MIAO_API_TOKEN": "&" * 32},
        ):
            with patch.dict("os.environ", invalid, clear=True):
                self.assertEqual(showcase.provider_for("gs", CN_UID), "mgg")

    def test_all_seven_requests_use_fixed_tls_hosts_and_pass_only_data(self) -> None:
        expected = {
            ("gs", "1"): ("miao", "miao.games", "/profile/data"),
            ("gs", "2"): ("enka", "enka.network", "/api/uid/"),
            ("gs", "3"): ("mgg", "profile.microgg.cn", "/api/uid/"),
            ("gs", "4"): ("hutao", "enka-api.hut.ao", "/"),
            ("sr", "2"): ("homo", "api.mihomo.me", "/sr_info/"),
            ("sr", "3"): ("avocado", "avocado.wiki", "/v1/raw/info/"),
            ("sr", "4"): ("enkaHSR", "enka.network", "/api/hsr/uid/"),
        }
        values = {"YUNZAI_MIAO_API_QQ": QQ, "YUNZAI_MIAO_API_TOKEN": TOKEN}
        payload = {"provider_data": True}
        avatars = {"10000042": {"level": 80}}
        for (game, selection), (provider, host, path) in expected.items():
            with (
                self.subTest(provider=provider),
                patch.dict("os.environ", values, clear=True),
                patch.object(showcase, "build_opener") as make_opener,
                patch.object(
                    showcase, "calculate", return_value={"avatars": avatars, "ttl": 240}
                ) as normalize,
            ):
                opener = make_opener.return_value
                opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
                self.assertEqual(
                    showcase.fetch_profile(game, CN_UID, selection), (avatars, 240)
                )
                request = opener.open.call_args.args[0]
                actual = urlsplit(request.full_url)
                self.assertEqual((actual.scheme, actual.hostname), ("https", host))
                self.assertEqual(request.get_method(), "GET")
                if provider == "miao":
                    self.assertEqual(actual.path, path)
                    self.assertEqual(
                        parse_qs(actual.query),
                        {
                            "uid": [CN_UID],
                            "qq": [QQ],
                            "token": [TOKEN],
                            "game": [game],
                            "version": ["2"],
                        },
                    )
                else:
                    self.assertEqual(actual.path, path + CN_UID)
                    self.assertEqual(actual.query, "")
                    self.assertNotIn(TOKEN, repr(request.headers))
                normalize.assert_called_once_with(
                    "normalizeShowcase",
                    provider=provider,
                    game=game,
                    uid=CN_UID,
                    payload=payload,
                )

    def test_miao_redirect_is_never_followed_or_included_in_failure(self) -> None:
        requests = []

        class Redirect(HTTPSHandler):
            def https_open(self, request):
                requests.append(request.full_url)
                headers = Message()
                headers["Location"] = f"https://other.invalid/?token={TOKEN}"
                result = addinfourl(io.BytesIO(b""), headers, request.full_url, 302)
                result.msg = "Found"
                return result

        values = {"YUNZAI_MIAO_API_QQ": QQ, "YUNZAI_MIAO_API_TOKEN": TOKEN}
        with (
            patch.dict("os.environ", values),
            patch.object(
                showcase,
                "build_opener",
                side_effect=lambda *handlers: build_opener(*handlers, Redirect()),
            ),
            patch.object(showcase, "calculate") as normalize,
            self.assertRaises(showcase.ShowcaseError) as failure,
        ):
            showcase.fetch_profile("gs", CN_UID)
        self.assertEqual([urlsplit(url).hostname for url in requests], ["miao.games"])
        self.assertNotIn(TOKEN, str(failure.exception))
        self.assertNotIn("other.invalid", str(failure.exception))
        self.assertTrue(failure.exception.__suppress_context__)
        normalize.assert_not_called()

    def test_bad_uid_cannot_build_a_request(self) -> None:
        with patch.object(showcase, "build_opener") as opener:
            for uid in (
                "12345678",
                "1112345678",
                "123456789/path",
                "1１２３４５６７８",
                "100000005",
            ):
                with self.subTest(uid=uid), self.assertRaises(showcase.ShowcaseError):
                    showcase.fetch_profile("gs", uid)
            with self.assertRaises(showcase.ShowcaseError):
                showcase.fetch_profile("zzz", CN_UID)
        opener.assert_not_called()

    def test_response_limit_and_sanitized_normalization_failures(self) -> None:
        with (
            patch.object(showcase, "build_opener") as make_opener,
            patch.object(showcase, "calculate") as normalize,
        ):
            opener = make_opener.return_value
            body = Mock(spec=io.BytesIO)
            body.read.return_value = b"x" * (showcase.MAX_RESPONSE_BYTES + 1)
            opener.open.return_value.__enter__.return_value = body
            with self.assertRaisesRegex(showcase.ShowcaseError, "数据过大"):
                showcase.fetch_profile("gs", CN_UID, "2")
            body.read.assert_called_once_with(showcase.MAX_RESPONSE_BYTES + 1)
            normalize.assert_not_called()

            opener.open.return_value = io.BytesIO(b"{}")
            normalize.return_value = {"error": f"secret response: {TOKEN}"}
            with self.assertRaises(showcase.ShowcaseError) as failure:
                showcase.fetch_profile("gs", CN_UID, "2")
            self.assertNotIn(TOKEN, str(failure.exception))

    def test_empty_and_provider_cooldown(self) -> None:
        with (
            patch.object(showcase, "_request_payload", return_value={}),
            patch.object(showcase, "calculate") as normalize,
        ):
            normalize.return_value = {"error": "empty", "avatars": {}, "ttl": 300}
            with self.assertRaisesRegex(showcase.ShowcaseError, "没有可用的角色"):
                showcase.fetch_profile("gs", CN_UID, "2")
            normalize.return_value = {"avatars": {"10000042": {}}, "ttl": 60}
            self.assertEqual(showcase.fetch_profile("gs", CN_UID, "2")[1], 180)


class ShowcaseRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from yunzai.game import Game
        from yunzai.store import Store
        from yunzai.transport import Target

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.game = Game(Store(Path(temporary.name) / "showcase.sqlite"))
        self.target = Target("qq", "90001", "90002", "", "test", "")
        self.game.store.bind(self.target.owner, "gs", CN_UID)
        self.selection = "0"
        self.game.profile_server = lambda game: self.selection

    async def test_profile_refresh_cache_deduplicates_and_switches_provider(
        self,
    ) -> None:
        contacted = []

        def request(request, **kwargs):
            host = urlsplit(request.full_url).hostname
            contacted.append(host)
            return io.BytesIO(json.dumps({"backend": host}).encode())

        def normalize(operation, provider, game, uid, payload):
            self.assertEqual(operation, "normalizeShowcase")
            self.assertEqual((game, uid), ("gs", CN_UID))
            self.assertEqual(payload["backend"], contacted[-1])
            header = (
                {"name": "Updated Nickname", "level": None, "sign": ""}
                if provider == "enka"
                else {"name": "Initial Nickname", "level": 60, "sign": "Showcase bio"}
            )
            return {
                "avatars": {"10000042": {"id": 10000042, "_source": provider}},
                "ttl": 400,
                "header": header,
            }

        async def list_data(operation, *, game, avatars):
            self.assertEqual(operation, "profileListData")
            self.assertEqual(game, "gs")
            row = avatars["10000042"]
            return {
                "ids": ["10000042"],
                "source": showcase.PROVIDER_LABELS[row["_source"]],
                "updateTime": {},
            }

        async def refresh():
            return await self.game.profile(
                self.target, "gs", "更新面板", group_rank=False
            )

        with (
            patch.dict("os.environ", {"YUNZAI_MIAO_API_TOKEN": ""}),
            patch.object(showcase, "build_opener") as make_opener,
            patch.object(showcase, "calculate", side_effect=normalize),
            patch.object(self.game, "calc", side_effect=list_data),
        ):
            make_opener.return_value.open.side_effect = request
            first, duplicate = await asyncio.gather(refresh(), refresh())
            self.assertEqual(first.values["source"], "MiniGG-Api")
            self.assertIn("冷却", duplicate)
            self.assertEqual(contacted, ["profile.microgg.cn"])
            first_time = self.game.store.player_profile_times("gs", CN_UID)["profile"]

            self.selection = "3"  # Same effective provider as automatic CN.
            self.assertIn("冷却", await refresh())
            self.assertEqual(contacted, ["profile.microgg.cn"])

            self.selection = "2"
            switched = await refresh()
            self.assertEqual(switched.values["source"], "Enka.Network")
            self.assertEqual(
                self.game.store.avatars("gs", CN_UID)["10000042"]["_source"], "enka"
            )
            self.assertGreaterEqual(
                self.game.store.player_profile_times("gs", CN_UID)["profile"],
                first_time,
            )
            expected_header = {
                "name": "Updated Nickname",
                "level": 60,
                "sign": "Showcase bio",
            }
            self.assertEqual(
                self.game.collection("gs", CN_UID, "喵喵查询").values["header"],
                expected_header,
            )
            self.selection = "4"
            with patch.object(
                showcase,
                "calculate",
                return_value={"error": "empty", "header": {"name": "Untrusted error"}},
            ):
                with self.assertRaises(showcase.ShowcaseError):
                    await refresh()
            self.assertEqual(
                self.game.store.player_header("gs", CN_UID), expected_header
            )

            self.selection = "0"
            switched_back = await refresh()
            self.assertEqual(switched_back.values["source"], "MiniGG-Api")
            self.assertEqual(
                contacted,
                [
                    "profile.microgg.cn",
                    "enka.network",
                    "enka-api.hut.ao",
                    "profile.microgg.cn",
                ],
            )

    async def test_command_shows_fixed_transport_failure_only(self) -> None:
        from maibot_sdk.context import PluginContext, PluginPaths

        from plugin import create_plugin
        from maibot_yunzai_services import showcase as plugin_showcase

        root = self.game.store.path.parent
        plugin = create_plugin()
        plugin.set_plugin_config(
            {
                "plugin": {"enabled": True, "config_version": "0.1.0"},
                "profile_server": "1",
            }
        )
        plugin._set_context(PluginContext("tiki.yunzai", paths=PluginPaths(root, root)))
        await plugin.on_load()
        self.addAsyncCleanup(plugin.on_unload)
        plugin.game.store.bind(self.target.owner, "gs", CN_UID)
        with (
            patch.dict(
                "os.environ", {"YUNZAI_MIAO_API_QQ": QQ, "YUNZAI_MIAO_API_TOKEN": TOKEN}
            ),
            patch.object(plugin_showcase, "build_opener") as make_opener,
            patch.object(plugin, "deliver", new=AsyncMock()) as delivery,
        ):
            make_opener.return_value.open.side_effect = OSError(f"failure with {TOKEN}")
            self.assertEqual(
                await plugin.profile_command(
                    text="#更新面板",
                    platform="qq",
                    user_id=self.target.user,
                    stream_id=self.target.stream,
                    message={"account_id": self.target.account},
                ),
                (True, None, 2),
            )
            await asyncio.gather(*plugin.inbox_tasks.values())
        self.assertEqual(
            delivery.await_args.args[1], "喵喵Api 展柜请求失败，请稍后重试"
        )
