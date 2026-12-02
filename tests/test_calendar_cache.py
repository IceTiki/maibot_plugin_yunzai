"""Exercise the optional Genshin corrections independently of the official feeds."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yunzai import calendar


class CalendarCacheTests(unittest.TestCase):
    def test_offline_retries_and_last_success_expiry(self) -> None:
        good = {"102": {"start": "2026-11-25 11:00", "end": "2026-12-09 04:00"}}
        response = {"status": 0, "data": {**good, "invalid": {}, "103": None}}
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(calendar.time, "time", return_value=10_000) as now,
            patch.object(calendar, "read_public") as read,
        ):
            folder = Path(temp)
            read.return_value = json.dumps(response).encode()
            self.assertEqual(calendar.genshin_extra_times(folder), good)
            self.assertEqual(calendar.genshin_extra_times(folder), good)
            read.assert_called_once()
            read.side_effect = OSError("offline")
            now.return_value += 601
            self.assertEqual(calendar.genshin_extra_times(folder), good)
            self.assertEqual(calendar.genshin_extra_times(folder), good)
            self.assertEqual(read.call_count, 2)
            now.return_value += 86_400
            self.assertEqual(calendar.genshin_extra_times(folder), {})
            self.assertEqual(read.call_count, 3)

    def test_empty_or_invalid_supplement_does_not_prevent_calendar_rendering(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(calendar, "read_public") as read,
        ):
            for i, payload in enumerate(
                (b"not-json", b"[]", b'{"status":1}', b'{"status":0,"data":[]}')
            ):
                folder = Path(temp) / str(i)
                folder.mkdir()
                read.return_value = payload
                self.assertEqual(calendar.genshin_extra_times(folder), {})
