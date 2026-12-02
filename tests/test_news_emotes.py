"""Check official forum emoticons in sanitized article body fragments."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


HERE = Path(__file__).resolve().parent
ROOT = next(parent for parent in (HERE, *HERE.parents) if (parent / "engine").is_dir())
STAGED = HERE / "news_emotes.py"
URL = "https://bbs-static.miyoushe.com/fixture/face.png"
OLD_URL = "https://img-static.mihoyo.com/fixture/other.png"
PICTURE = "https://upload-bbs.miyoushe.com/fixture/article.png"
HOSTILE = "https://evil.invalid/fixture.png"
NAME = "小派蒙&打招呼"
PACKET = {
    "retcode": 0,
    "data": {
        "list": [
            {"icon": "", "list": [{"name": "不可用", "icon": URL}]},
            {
                "icon": URL,
                "list": [
                    {"name": NAME, "icon": OLD_URL},
                    {"name": NAME, "icon": URL},
                    {"name": "非官方", "icon": HOSTILE},
                    {"name": "异常网址", "icon": "https://[bad"},
                    {"name": "缺图", "icon": ""},
                ],
            },
        ]
    },
}


def candidate(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if STAGED.is_file():
    news_emotes = candidate("yunzai._news_emotes_candidate", STAGED)
    with patch.dict(sys.modules, {"yunzai.news_emotes": news_emotes}):
        news = candidate("yunzai._news_candidate", HERE / "news.py")
else:
    from yunzai import news, news_emotes


class NewsEmoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    async def test_catalog_filters_and_reuses_last_valid_cache(self) -> None:
        parts = [f"<p>", f"_({NAME})_(不可用)_(非官方)_(异常网址)_(缺图)", "</p>"]
        with patch.object(
            news_emotes, "read_public", return_value=json.dumps(PACKET).encode()
        ) as fetch:
            self.assertEqual(
                await news_emotes.article_emotes(parts, 2, self.root), {NAME: URL}
            )
            self.assertEqual(
                await news_emotes.article_emotes(parts, 2, self.root), {NAME: URL}
            )
            fetch.assert_called_once_with(
                news_emotes.EMOTICON_SET + "2", 8 * 1024 * 1024, timeout=4
            )
        cache = self.root / "emoticons-2.json"
        expired = time.time() - 2 * news_emotes.CATALOG_MAX_AGE
        os.utime(cache, (expired, expired))
        with patch.object(news_emotes, "read_public", side_effect=TimeoutError):
            self.assertEqual(
                await news_emotes.article_emotes(parts, 2, self.root), {NAME: URL}
            )
            self.assertEqual(await news_emotes.article_emotes(parts, 6, self.root), {})

    async def test_already_safe_body_has_no_emoticon_network_call(self) -> None:
        parts = [
            '<img src="https://upload-bbs.miyoushe.com/_(样例)">',
            "全角_（样例）",
            "</p>",
        ]
        with patch.object(news_emotes, "read_public") as fetch:
            self.assertEqual(await news_emotes.article_emotes(parts, 2, self.root), {})
            fetch.assert_not_called()

    async def test_article_only_renders_cached_official_emotes_in_visible_text(
        self,
    ) -> None:
        content = (
            "<p>你好 _(小派蒙&amp;打招呼) &lt;em&gt; _(未知) _（小派蒙&amp;打招呼）"
            '<span title="_(小派蒙&打招呼)">标签</span>'
            "<script>_(小派蒙&打招呼)</script>"
            f'<img src="{PICTURE}"></p>'
        )
        data = {
            "post": {
                "post": {"content": content, "subject": "合成正文", "created_at": 1},
                "user": {},
            }
        }
        service = SimpleNamespace(store=SimpleNamespace(path=self.root / "data.sqlite"))
        with (
            patch.object(news, "api", return_value=data),
            patch.object(
                news_emotes, "read_public", return_value=json.dumps(PACKET).encode()
            ),
            patch.object(
                news,
                "pictures",
                AsyncMock(
                    return_value={URL: "loaded-face.png", PICTURE: "loaded-article.png"}
                ),
            ) as pictures,
        ):
            card = await news.article(service, "gs", "123")
            rendered = card.values["data"]["dataConent"]
            self.assertEqual(rendered.count('class="emoticon-image"'), 1)
            self.assertIn(f'src="{URL}" alt="_(小派蒙&amp;打招呼)"', rendered)
            self.assertIn("&lt;em&gt; _(未知) _（小派蒙&amp;打招呼）", rendered)
            self.assertNotIn("<script>", rendered)
            self.assertNotIn("title=", rendered)
            self.assertIn(PICTURE, rendered)
            self.assertIn(URL, pictures.await_args.args[1])
            pictures.return_value = {PICTURE: "loaded-article.png"}
            card = await news.article(service, "gs", "123")
            rendered = card.values["data"]["dataConent"]
            self.assertNotIn('class="emoticon-image"', rendered)
            self.assertIn("你好 _(小派蒙&amp;打招呼)", rendered)

    @unittest.skipUnless(
        os.environ.get("GENSHIN_REFERENCE") and shutil.which("node"),
        "Set GENSHIN_REFERENCE to the pinned genshin checkout",
    )
    async def test_fixed_model_uses_same_ascii_marker_and_inline_asset(self) -> None:
        script = r"""
const fs = require('node:fs'), path = require('node:path')
const input = JSON.parse(fs.readFileSync(0,'utf8'))
const source = fs.readFileSync(path.join(input.reference,'model/mysNews.js'),'utf8')
  .replace(/^import .+$/gm,'').replace('export default class','class')
const Model = new Function('base',source+'\nreturn MysNews')(class {})
const model = new Model({})
model.postData = async (kind,data) => {
  if (kind !== 'emoticon' || data.gids !== 2) throw Error('Unexpected provider input')
  return input.packet
}
;(async()=>{
  const result = await model.detalData({post:{content:input.content,images:[],created_at:0}},2)
  process.stdout.write(result.post.content)
})().catch(error=>{console.error(error);process.exitCode=1})
"""
        content = f"前缀 _({NAME}) _（{NAME}） _(未知)"
        response = subprocess.run(
            ["node", "-e", script],
            input=json.dumps(
                {
                    "packet": PACKET,
                    "content": content,
                    "reference": os.environ["GENSHIN_REFERENCE"],
                }
            ),
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertIn(f'<img class="emoticon-image" src="{URL}"/>', response.stdout)
        self.assertIn(f"_（{NAME}）", response.stdout)
        self.assertNotIn("_(未知)", response.stdout)
        with patch.object(
            news_emotes, "read_public", return_value=json.dumps(PACKET).encode()
        ):
            found = await news_emotes.article_emotes([content], 2, self.root)
        local = news_emotes.render_emotes([content], found, {URL: "cached.png"})
        self.assertIn(f'<img class="emoticon-image" src="{URL}"', local)
        self.assertIn("_(未知)", local)
