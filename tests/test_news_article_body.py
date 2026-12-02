"""Check anonymous MiYouShe article formats without storing upstream HTML."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from yunzai import news

FIRST = "https://upload-bbs.miyoushe.com/first.png"
SECOND = "https://upload-bbs.miyoushe.com/second.png"
EXTERNAL = "https://external.example/cover.png"


def delta(*images: str) -> str:
    return json.dumps(
        [{"insert": "标题\n"}, *({"insert": {"image": url}} for url in images)]
    )


class NewsArticleBodyTests(unittest.IsolatedAsyncioTestCase):
    async def render(self, content: str, structured: str, sources=()):
        packet = {
            "post": {
                "post": {
                    "subject": "合成资讯",
                    "created_at": 0,
                    "content": content,
                    "structured_content": structured,
                    "images": list(sources),
                },
            },
        }
        service = SimpleNamespace(store=SimpleNamespace(path=Path("dummy.sqlite")))
        with (
            patch.object(news, "api", return_value=packet),
            patch.object(news, "pictures", new=AsyncMock(return_value={})) as pictures,
        ):
            view = await news.article(service, "gs", "111")
        return view.values["data"]["dataConent"], pictures.await_args.args[1]

    async def test_restores_ordered_images_in_their_html_paragraphs(self):
        markup, images = await self.render(
            "<p>开头</p><div><img style='width:100%'></div>"
            "<p>中段</p><div><img style='width:100%'></div><p>结尾</p>",
            delta(FIRST, SECOND),
            sources=(FIRST, SECOND, EXTERNAL),
        )
        self.assertEqual(
            markup,
            f'<p>开头</p><div><img src="{FIRST}"></div><p>中段</p>'
            f'<div><img src="{SECOND}"></div><p>结尾</p>',
        )
        self.assertTrue({FIRST, SECOND} <= images)
        self.assertNotIn(EXTERNAL, images)

    async def test_aligned_explicits_stay_and_nonofficial_slots_are_ignored(self):
        markup, images = await self.render(
            f'<p><img src="{FIRST}?quality=80"><img></p><p><img></p>',
            delta(FIRST, SECOND, EXTERNAL),
        )
        self.assertEqual(
            markup, f'<p><img src="{FIRST}?quality=80"><img src="{SECOND}"></p><p></p>'
        )
        self.assertNotIn(EXTERNAL, images)

    async def test_mismatched_delta_never_guesses_which_image_to_place(self):
        for structured in (delta(SECOND, FIRST), delta(FIRST), "broken"):
            with self.subTest(structured=structured):
                markup, images = await self.render(
                    f'<p><img src="{FIRST}"></p><div><img></div>',
                    structured,
                    sources=(FIRST, SECOND),
                )
                self.assertEqual(markup, f'<p><img src="{FIRST}"></p><div></div>')
                self.assertNotIn(SECOND, images)

    async def test_album_keeps_authoritative_image_order(self):
        markup, images = await self.render(
            json.dumps({"imgs": [SECOND, EXTERNAL, FIRST]}),
            delta(FIRST, SECOND),
        )
        self.assertEqual(markup, f'<img src="{SECOND}"><img src="{FIRST}">')
        self.assertNotIn(EXTERNAL, images)
