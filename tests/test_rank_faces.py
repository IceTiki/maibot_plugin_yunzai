"""Offline checks for leaderboard QQ avatars and their character fallback."""

import asyncio
import os
import tempfile
import time
import unittest
from email.message import Message
from io import BytesIO
from pathlib import Path
from threading import Event
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, addinfourl, build_opener
from unittest.mock import patch

from PIL import Image

from yunzai import rank_faces
from yunzai.rankings import Rankings
from yunzai.store import Store


def picture(color="gold") -> bytes:
    output = BytesIO()
    Image.new("RGB", (200, 200), color).save(output, "JPEG")
    return output.getvalue()


class RankFaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "rank.sqlite")
        Rankings(self.store)

    def owners(self, *rows) -> None:
        with self.store.connection(True) as db:
            db.executemany(
                """INSERT INTO rank_uid_owners(account,uid,qq,expires)
                VALUES(?,?,?,?)""",
                rows,
            )

    async def test_visible_rows_belong_to_bot_and_use_one_cached_image(self) -> None:
        now = int(time.time())
        self.owners(
            ("90001", "100000011", "54321", None),
            ("90002", "100000011", "54322", None),
            ("90002", "100000015", "54328", None),
            ("90001", "100000012", "54323", now - 1),
            ("90001", "100000013", "54324&bad=1", None),
            ("90001", "100000014", "54325", None),
            ("90001", "100000016", "54321", now + 60),
            ("90001", "100000017", "５４３２７", None),
        )
        rows = [
            {"uid": "100000011"},
            {"uid": "100000011"},
            {"uid": "100000012"},
            {"uid": "100000013"},
            {"uid": "100000015"},
            {"uid": "100000016"},
            {"uid": "100000017"},
        ]
        expected = rank_faces.FACE_URL + "54321"
        with patch.object(rank_faces, "_download", return_value=picture()) as fetch:
            files = await rank_faces.prepare_rank_faces(self.store, "90001", rows)
        self.assertEqual(list(files), [expected])
        self.assertEqual(fetch.call_args.args[0], expected)
        fetch.assert_called_once()
        with Image.open(files[expected]) as photo:
            self.assertEqual((photo.format, photo.size), ("PNG", (160, 160)))
        self.assertEqual(
            [row.get("qqFace") for row in rows],
            [expected, expected, None, None, None, expected, None],
        )
        with patch.object(
            rank_faces, "_download", side_effect=OSError("offline")
        ) as fetch:
            self.assertEqual(
                await rank_faces.prepare_rank_faces(self.store, "90001", rows), files
            )
        fetch.assert_not_called()
        with patch.object(rank_faces, "_download", return_value=picture()) as fetch:
            other = await rank_faces.prepare_rank_faces(self.store, "90002", rows[:1])
        other_url = rank_faces.FACE_URL + "54322"
        self.assertEqual(list(other), [other_url])
        self.assertNotEqual(other[other_url], files[expected])

    async def test_invalid_and_oversized_responses_leave_character_avatar(self) -> None:
        uid = "100000011"
        self.owners(("90001", uid, "54321", None))
        for failure in (
            b"<html>not an avatar</html>",
            b"x" * (rank_faces.MAX_BYTES + 1),
        ):
            row = {
                "uid": uid,
                "avatar": {"id": 10000042},
                "qqFace": "https://bad.invalid/",
            }
            with patch.object(rank_faces, "_download", return_value=failure):
                files = await rank_faces.prepare_rank_faces(self.store, "90001", [row])
            self.assertEqual(files, {})
            self.assertEqual(row, {"uid": uid, "avatar": {"id": 10000042}})

    async def test_cold_download_count_and_wait_are_bounded(self) -> None:
        self.owners(
            *(("90001", str(100000100 + i), str(50000 + i), None) for i in range(20))
        )
        rows = [{"uid": str(100000100 + i)} for i in range(20)]
        with (
            patch.object(rank_faces, "MAX_DOWNLOADS", 2),
            patch.object(rank_faces, "_download", return_value=picture()) as fetch,
        ):
            files = await rank_faces.prepare_rank_faces(self.store, "90001", rows)
        self.assertEqual(len(files), 2)
        self.assertEqual(fetch.call_count, 2)

        release = Event()

        def slow(*args):
            release.wait(2)
            return None

        try:
            with (
                patch.object(rank_faces, "TOTAL_WAIT", 0.15),
                patch.object(rank_faces, "_cache_thumbnail", side_effect=slow),
            ):
                result = await asyncio.wait_for(
                    rank_faces.prepare_rank_faces(self.store, "90001", rows), timeout=1
                )
            self.assertEqual(result, files)
            self.assertEqual(sum("qqFace" in row for row in rows), 2)
        finally:
            release.set()

    async def test_stale_avatar_survives_failure_and_is_atomically_replaced(
        self,
    ) -> None:
        row = {"uid": "100000011"}
        self.owners(("90001", row["uid"], "54321", None))
        with patch.object(rank_faces, "_download", return_value=picture()):
            files = await rank_faces.prepare_rank_faces(self.store, "90001", [row])
        path = Path(files[row["qqFace"]])
        initial = path.read_bytes()
        stale = time.time() - rank_faces.CACHE_TTL - 1
        os.utime(path, (stale, stale))

        with patch.object(
            rank_faces, "_download", side_effect=OSError("offline")
        ) as fetch:
            self.assertEqual(
                await rank_faces.prepare_rank_faces(self.store, "90001", [row]), files
            )
        fetch.assert_called_once()
        self.assertEqual(path.read_bytes(), initial)
        self.assertLess(path.stat().st_mtime, time.time() - rank_faces.CACHE_TTL)

        with patch.object(
            rank_faces, "_download", return_value=picture("blue")
        ) as fetch:
            self.assertEqual(
                await rank_faces.prepare_rank_faces(self.store, "90001", [row]), files
            )
        fetch.assert_called_once()
        self.assertNotEqual(path.read_bytes(), initial)
        with patch.object(rank_faces, "_download") as fetch:
            self.assertEqual(
                await rank_faces.prepare_rank_faces(self.store, "90001", [row]), files
            )
        fetch.assert_not_called()

    def test_only_qlogo_https_redirects_are_followed(self) -> None:
        start = rank_faces.FACE_URL + "54321"
        content = picture()
        for destination, allowed in (
            ("https://img.qlogo.cn/avatar/new", True),
            ("https://qlogo.cn:443/avatar/new", True),
            ("//img.qlogo.cn/avatar/new", True),
            ("http://img.qlogo.cn/avatar/new", False),
            ("https://qlogo.cn.example.com/avatar/new", False),
            ("https://other.test/avatar/new", False),
            ("https://user:pass@qlogo.cn/avatar/new", False),
            ("https://@qlogo.cn/avatar/new", False),
            ("https://qlogo.cn:8443/avatar/new", False),
        ):
            visited = []

            class FakeHTTPS(HTTPSHandler):
                def https_open(self, request):
                    visited.append(request.full_url)
                    headers = Message()
                    code, body, message = 200, content, "OK"
                    if request.full_url == start:
                        headers["Location"] = destination
                        code, body, message = 302, b"", "Found"
                    response = addinfourl(
                        BytesIO(body), headers, request.full_url, code
                    )
                    response.msg = message
                    return response

            with (
                self.subTest(destination=destination),
                patch.object(
                    rank_faces,
                    "build_opener",
                    side_effect=lambda *handlers: build_opener(*handlers, FakeHTTPS()),
                ),
            ):
                deadline = time.monotonic() + 2
                if allowed:
                    self.assertEqual(rank_faces._download(start, deadline), content)
                else:
                    with self.assertRaises(HTTPError):
                        rank_faces._download(start, deadline)
                self.assertEqual(len(visited), 2 if allowed else 1)
