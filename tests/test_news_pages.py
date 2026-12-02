"""Check the Python transport contract for native news pagination."""

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from yunzai import media


class NewsPaginationTests(unittest.TestCase):
    def test_pages_are_read_in_order_and_no_long_png_is_requested(self):
        seen = []

        def render(_, *, input, **kwargs):
            config = json.loads(input)
            seen.append(config)
            output = Path(config["output"])
            if config["newsPages"]:
                for index in (2, 1):
                    output.with_name(f"{output.stem}-{index}.jpg").write_bytes(
                        f"page {index}".encode()
                    )
                self.assertFalse(output.exists())
                result = {"pageCount": 2}
            else:
                output.write_bytes(b"ordinary PNG")
                result = {}
            return SimpleNamespace(returncode=0, stdout=json.dumps({"result": result}))

        with patch.object(media, "browser", return_value="fixture"), patch.object(
            media.subprocess, "run", side_effect=render
        ):
            self.assertEqual(
                media.render_news_pages(media.MiaoView("newsArticle", {})),
                [b"page 1", b"page 2"],
            )
            self.assertEqual(media.render_miao(media.MiaoView("help", {})), b"ordinary PNG")
        self.assertEqual([config["newsPages"] for config in seen], [True, False])
        self.assertEqual([Path(config["output"]).suffix for config in seen], [".jpg", ".png"])

    def test_only_news_modes_use_multipage_and_invalid_count_fails(self):
        with self.assertRaisesRegex(ValueError, "仅用于资讯"):
            media.render_news_pages(media.MiaoView("help", {}))
        with patch.object(media, "browser", return_value="fixture"), patch.object(
            media.subprocess, "run",
            return_value=SimpleNamespace(returncode=0,stdout='{"result":{"pageCount":0}}'),
        ):
            with self.assertRaisesRegex(ValueError, "分页截图为空"):
                media.render_news_pages(media.MiaoView("newsList", {}))

