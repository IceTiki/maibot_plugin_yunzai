"""Replay ordinary QQ news requests against pinned and synthetic data."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from yunzai import news
from yunzai.media import MiaoView
from yunzai.store import Store

OLD_MODEL = r"""
import fs from 'node:fs'
import vm from 'node:vm'
import path from 'node:path'
import {createRequire} from 'node:module'
const Untrusted = JSON.parse(fs.readFileSync(0,'utf8'))
const lodash = createRequire(path.resolve('engine/package.json'))('lodash')
const scope = {base:class {constructor(e){this.e=e}},lodash}
vm.runInNewContext(Untrusted.original.replace(/^import .+$/gm,'')
   .replace('export default class MysNews','globalThis.Model = class MysNews'),scope)
const cases = []
for (const [msg,gid,search] of Untrusted.inputs) {
  const model = new scope.Model({msg,reply() {}})
  const request = []
  const posts = [1,2,3].map(post_id=>({post:{post_id,subject:'合成',created_at:123456789}}))
  model.postData = async (type,params)=>{request.push([type,params]);return {data:{list:posts,posts}}}
  model.newsDetail = async id=>({data:{post:{subject:'主题'+id}}})
  model.render = ()=>'<image>'
  const parts = search ? await model.mysSearch() : await model.getNews(gid)
  cases.push({request, parts})
}
process.stdout.write(JSON.stringify(cases),()=>process.exit(0))
"""

INPUTS = (
    ("##星铁资讯列表2", 6, False),
    ("公告0002", 2, False),
    ("#米游社观星11", 2, True),
)


class NewsCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.service = SimpleNamespace(
            store=Store(Path(temporary.name) / "news.sqlite")
        )
        self.posts = [
            {"post": {"post_id": i, "subject": "合成", "created_at": 123456789}}
            for i in (1, 2, 3)
        ]

    async def run_case(self, raw, game="gs", *, data=None):
        async def article(_, selected, post_id):
            return MiaoView(
                "newsArticle",
                {
                    "game": selected,
                    "data": {"data": {"post": {"subject": "主题" + post_id}}},
                },
            )

        with (
            patch.object(
                news,
                "api",
                return_value=(
                    data
                    if data is not None
                    else {
                        "list": self.posts,
                        "posts": self.posts,
                    }
                ),
            ) as api,
            patch.object(news, "article", side_effect=article) as detail,
            patch.object(news, "pictures", new=AsyncMock(return_value={})),
        ):
            result = await news.render(self.service, game, raw.lstrip("#"))
        return result, api.call_args, detail.await_args

    async def test_bare_list_repeated_hashes_numbered_details_and_search(self):
        for text in ("公告", "##星铁资讯列表2", "公告0002", "#米游社观星11"):
            self.assertIsNotNone(re.fullmatch(news.PATTERN, text))
        self.assertIsNone(re.fullmatch(news.PATTERN, "今日公告摘要"))
        listing, api, detail = await self.run_case("##星铁资讯列表2")
        self.assertEqual(api.kwargs, {"gids": 6, "page_size": 5, "type": 3})
        self.assertIsNone(detail)
        self.assertEqual(
            (listing.mode, listing.values["data"]["game"]), ("newsList", "崩坏星穹铁道")
        )
        self.assertEqual(
            listing.values["caption"], "崩坏星穹铁道资讯：米游社崩坏星穹铁道资讯列表"
        )
        view, api, detail = await self.run_case("公告0002")
        self.assertEqual(api.kwargs, {"gids": 2, "page_size": 20, "type": 1})
        self.assertEqual(detail.args[2], "2")
        self.assertEqual(view.values["caption"], "原神公告：主题2")
        view, api, detail = await self.run_case("#米游社观星11")
        self.assertEqual(api.kwargs["keyword"], "观星")
        self.assertEqual(detail.args[2], "2")
        self.assertEqual(view.values["caption"], "主题2")

    async def test_invalid_number_and_empty_response_keep_friendly_feedback(self):
        view, _, detail = await self.run_case("公告" + "9" * 5000)
        self.assertIn("请输入1-20", view)
        self.assertIsNone(detail)
        view, _, detail = await self.run_case("活动列表", data={"list": []})
        self.assertEqual(view, "暂无最新活动")
        self.assertIsNone(detail)

    async def test_share_text_uses_the_post_id_in_the_official_link(self):
        text = "2026 年分享：miyoushe.com/ys/article/456789?from=qq"
        self.assertIsNotNone(re.fullmatch(news.PATTERN, text))
        view, api, detail = await self.run_case(text)
        self.assertIsNone(api)
        self.assertEqual(detail.args[1:], ("gs", "456789"))
        self.assertEqual(view.values["caption"], "主题456789")
        for text in (
            "https://notmiyoushe.com/ys/article/456789",
            "https://miyoushe.com.invalid/ys/article/456789",
            "https://user@miyoushe.com/ys/article/456789",
            "https://miyoushe.com/ys/article/12345678901234567",
        ):
            self.assertIsNone(re.fullmatch(news.PATTERN, text))

    async def test_search_declines_checkin_and_estimate_accepts_short_zenless_name(
        self,
    ):
        for text in ("#米游社签到", "#mys原神签到教程"):
            self.assertIsNone(re.fullmatch(news.PATTERN, text))
            view, api, detail = await self.run_case(text)
            self.assertIsNone(view)
            self.assertIsNone(api)
            self.assertIsNone(detail)
        self.assertIsNotNone(re.fullmatch(news.PATTERN, "绝区预估"))
        view, api, detail = await self.run_case(
            "绝区预估", data={"list": [{"post": {"post": {"post_id": "456"}}}]}
        )
        self.assertEqual(api.kwargs["keyword"], "菲林统计汇总")
        self.assertEqual(detail.args[1:], ("zzz", "456"))
        self.assertEqual(view.values["caption"], "主题456")

    async def test_deleted_post_is_business_feedback_without_downloads(self):
        with (
            patch.object(news, "read_public", return_value=b'{"retcode":1101}'),
            patch.object(news, "pictures", new=AsyncMock()) as pictures,
        ):
            deleted = await news.render(
                self.service, "gs", "https://www.miyoushe.com/ys/article/456"
            )
        self.assertEqual(deleted, "米游社帖子已删除。")
        pictures.assert_not_awaited()

    @unittest.skipUnless(
        os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset"
    )
    async def test_fixed_model_returns_same_requests_and_qq_title(self):
        ref = Path(os.environ["GENSHIN_REFERENCE"]) / "model" / "mysNews.js"
        result = subprocess.run(
            ["node", "--input-type=module", "-e", OLD_MODEL],
            input=json.dumps(
                {"original": ref.read_text(encoding="utf-8"), "inputs": INPUTS}
            ),
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
            cwd=Path(news.__file__).resolve().parents[1],
        )
        expected = json.loads(result.stdout)
        for (text, _, _), fixed in zip(INPUTS, expected, strict=True):
            view, api, _ = await self.run_case(text)
            params = fixed["request"][0][1]
            if "type" in params:
                params["type"] = int(params["type"])
            self.assertEqual(api.kwargs, params)
            self.assertEqual(fixed["parts"], [view.values["caption"], "<image>"])
