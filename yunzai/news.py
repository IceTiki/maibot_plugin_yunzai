"""Public HoYoLAB news lists, article previews and searches."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, quote
from urllib.error import HTTPError

from .calendar import SOURCES, artwork, cached_json, official_image, read_public
from .diary import CN
from .media import MiaoView
from .news_emotes import article_emotes, render_emotes

GIDS = {"gs": 2, "sr": 6, "bbb": 1, "bb": 3, "wd": 4, "zzz": 8}
NAMES = {
    "gs": "原神",
    "sr": "星铁",
    "bbb": "崩坏三",
    "bb": "崩坏学园二",
    "wd": "未定事件簿",
    "zzz": "绝区零",
}
GAMES = {
    "原神": "gs",
    "官方": "gs",
    "崩坏三": "bbb",
    "崩三": "bbb",
    "崩坏学园二": "bb",
    "崩坏二": "bb",
    "崩二": "bb",
    "未定事件簿": "wd",
    "未定": "wd",
    "星铁": "sr",
    "绝区零": "zzz",
}
PREFIX = "|".join(sorted(GAMES, key=len, reverse=True))
SLUGS = {"gs": "ys", "sr": "sr", "zzz": "zzz", "bbb": "bh3", "bb": "bh2", "wd": "wd"}
ARTICLE = (
    r"(?<![A-Za-z0-9_.@/-])(?:https?://)?(?:www\.)?(?:bbs\.mihoyo\.com|miyoushe\.com)"
    r"/(ys|sr|zzz|bh3|bh2|wd)/article/([0-9]{1,16})(?![A-Za-z0-9_/-])"
)
ARTICLE_SHARE = rf"[\s\S]*?{ARTICLE}[\s\S]*"
SEARCH = r"#(?:米游社|mys)(?![^\r\n]*签到).{0,90}"
ESTIMATE = r"(?:原石|星琼|崩三|崩坏三|水晶|绝区|菲林|zzz)?(?:预估|盘点)"
NEWS_LIST = r"(公告|资讯|活动)((?:列表|[0-9])*)"
NEWS_QUERY = rf"(?:{PREFIX})?{NEWS_LIST}"
VIEW_NAMES = {**NAMES, "sr": "崩坏星穹铁道", "bb": "崩坏二"}
PATTERN = rf"(?:(?:#*|\*){NEWS_QUERY}|{SEARCH}|{ARTICLE_SHARE}|[#*]?(?:原神|星铁|绝区零)?{ESTIMATE})"
BASE = "https://bbs-api.miyoushe.com/"
LIST = "https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList"


class ArticleDeleted(ValueError):
    """The official API no longer serves this specific article."""


def api(endpoint: str, *, response_limit: int = 8 * 1024 * 1024, **params) -> dict:
    raw = read_public(endpoint + "?" + urlencode(params), response_limit)
    packet = json.loads(raw)
    code = packet.get("retcode")
    if code == 1101 and endpoint == BASE + "post/wapi/getPostFull":
        raise ArticleDeleted
    if code != 0:
        raise ValueError("米游社资讯服务暂不可用")
    return packet.get("data") or {}


class ArticleBody(HTMLParser):
    """Keep the article's text, basic formatting and official image URLs."""

    tags = {
        "p",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "strong",
        "em",
        "b",
        "i",
        "u",
        "ol",
        "ul",
        "li",
        "blockquote",
        "div",
        "span",
        "hr",
    }

    def __init__(self):
        super().__init__()
        self.markup = []
        self.images = set()
        self.image_slots: list[tuple[int, str]] = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe", "object"}:
            self.ignored += 1
        if self.ignored:
            return
        if tag in self.tags:
            self.markup.append("<" + tag + ">")
        if tag == "img":
            url = dict(attrs).get("src") or ""
            self.image_slots.append((len(self.markup), url))
            if self.is_official_image(url):
                self.markup.append(self.image_markup(url))
            elif not url:
                self.markup.append("")

    def image_markup(self, url: str) -> str:
        self.images.add(url)
        return '<img src="' + html.escape(url, quote=True) + '">'

    @staticmethod
    def is_official_image(url: object) -> bool:
        try:
            return official_image(url)
        except ValueError:
            return False

    def restore_images(self, structured: str | list | None) -> None:
        """Fill HTML placeholders using the corresponding MiYouShe Delta slots."""
        if not any(not url for _, url in self.image_slots):
            return
        if isinstance(structured, str):
            try:
                structured = json.loads(structured)
            except ValueError:
                return
        if not isinstance(structured, list):
            return
        inserts = (
            operation.get("insert")
            for operation in structured
            if isinstance(operation, dict)
        )
        ordered = [
            insert["image"]
            for insert in inserts
            if isinstance(insert, dict) and "image" in insert
        ]
        if len(ordered) != len(self.image_slots):
            return
        for (_, embedded), candidate in zip(self.image_slots, ordered):
            if embedded and (
                not isinstance(candidate, str)
                or re.split(r"[?#]", embedded, maxsplit=1)[0]
                != re.split(r"[?#]", candidate, maxsplit=1)[0]
            ):
                return
        for (index, embedded), url in zip(self.image_slots, ordered):
            if not embedded and self.is_official_image(url):
                self.markup[index] = self.image_markup(url)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "iframe", "object"}:
            self.ignored = max(0, self.ignored - 1)
        elif not self.ignored and tag in self.tags and tag not in {"br", "hr"}:
            self.markup.append("</" + tag + ">")

    def handle_data(self, data):
        if not self.ignored:
            self.markup.append(html.escape(data))


async def pictures(folder: Path, urls: set[str]) -> dict:
    folder.mkdir(exist_ok=True)
    limit = asyncio.Semaphore(5)

    async def fetch(url):
        async with limit:
            return url, await asyncio.to_thread(artwork, url, folder)

    return {
        k: v
        for k, v in await asyncio.gather(
            *(fetch(url) for url in sorted(urls) if official_image(url))
        )
        if v
    }


async def render(service, game: str, cmd: str):
    cmd = cmd.strip()
    for name in sorted(GAMES, key=len, reverse=True):
        if cmd.startswith(name):
            game, cmd = GAMES[name], cmd[len(name) :]
            break
    gid = GIDS[game]
    folder = service.store.path.parent / "news-cache"
    match = re.fullmatch(NEWS_LIST, cmd)
    kind = None
    if match:
        kind, which = match.groups()
        listing = "列表" in which
        data = await asyncio.to_thread(
            api,
            LIST,
            gids=gid,
            page_size=5 if listing else 20,
            type={"公告": 1, "活动": 2, "资讯": 3}[kind],
        )
        rows = data.get("list") or []
        if not rows:
            return "暂无最新" + kind
        if listing:
            imgs = set()
            result = []
            suffix = "?x-oss-process=image/resize,s_200/quality,q_80/auto-orient,0/interlace,1/format,jpg"
            for row in rows:
                post = row["post"]
                cover = next(
                    (u for u in post.get("images", []) if official_image(u)), ""
                )
                if cover:
                    imgs.add(cover + suffix)
                result.append(
                    {
                        "post": {
                            "subject": post["subject"],
                            "content": post.get("content", ""),
                            "images": [cover],
                            "created_at": datetime.fromtimestamp(
                                int(post["created_at"]), CN
                            ).strftime("%Y/%m/%d %H:%M:%S"),
                        }
                    }
                )
            return MiaoView(
                "newsList",
                {
                    "game": game,
                    "data": {
                        "game": VIEW_NAMES[game],
                        "typeName": kind,
                        "data": result,
                    },
                    "caption": f"{VIEW_NAMES[game]}{kind}：米游社{VIEW_NAMES[game]}{kind}列表",
                    "newsImages": await pictures(folder, imgs),
                },
            )
        digits = which.lstrip("0")
        index = 1
        if which:
            index = int(digits or 0) if len(digits) <= 2 else 21
        if not 1 <= index <= len(rows):
            return "目前只查前20条最新的公告，请输入1-20之间的整数。"
        post_id = str(rows[index - 1]["post"]["post_id"])
    elif cmd.startswith(("米游社", "mys")):
        if "签到" in cmd:
            return None
        word = re.sub(r"^(?:米游社|mys)", "", cmd).strip()
        if not word:
            return "请输入关键字，如#米游社七七"
        index = 0
        if word[-1] in "0123456789":
            suffix = word[-1]
            index = int(suffix)
            word = word.strip(suffix).strip()
        if not word:
            return "请输入关键字，如#米游社七七"
        try:
            data = await asyncio.to_thread(
                api, BASE + "post/wapi/searchPosts", gids=2, size=20, keyword=word
            )
        except HTTPError as err:
            if err.code not in {403, 429}:
                raise
            return (
                f"米游社搜索暂不可用，可在官方页面查看：\nhttps://www.miyoushe.com/{SLUGS[game]}/search?keyword="
                + quote(word)
            )
        rows = data.get("posts") or []
        if index >= len(rows):
            return "搜索不到您要的结果，换个关键词试试呗~"
        post_id = str(rows[index]["post"]["post_id"])
    elif re.fullmatch(ESTIMATE, cmd):
        if "星琼" in cmd:
            game = "sr"
        if "水晶" in cmd:
            game = "bbb"
        if "菲林" in cmd or "绝区" in cmd or "zzz" in cmd:
            game = "zzz"
        keyword, author = {
            "sr": ("星琼统计汇总", 137101761),
            "bbb": ("水晶统计", 80216695),
            "zzz": ("菲林统计汇总", 137101761),
        }.get(game, ("原石统计汇总", 137101761))
        data = await asyncio.to_thread(
            api,
            BASE + "painter/api/user_instant/search/list",
            keyword=keyword,
            uid=author,
            size=20,
            offset=0,
            sort_type=2,
        )
        rows = data.get("list") or []
        if not rows:
            return "暂无数据"
        post_id = str(rows[0]["post"]["post"]["post_id"])
    else:
        link = re.search(ARTICLE, cmd)
        if not link:
            return None
        game = next(code for code, slug in SLUGS.items() if slug == link[1])
        post_id = link[2]
    view = await article(service, game, post_id)
    if isinstance(view, MiaoView):
        post = view.values["data"]["data"]["post"]
        subject = post["subject"]
        view.values["caption"] = (
            f"{VIEW_NAMES[game]}{kind}：{subject}" if kind else subject
        )
        if re.fullmatch(ESTIMATE, cmd) and post.get("images"):
            view.values["estimateCover"] = post["images"][0]
    return view


async def estimate_cover(folder: Path, url: str) -> bytes | None:
    """Load the extra picture attached to multipage income estimates."""
    if not ArticleBody.is_official_image(url):
        return None
    image = (
        url
        + "?x-oss-process=image//resize,s_600/quality,q_80/auto-orient,0/interlace,1/format,jpg"
    )
    files = await pictures(folder / "news-images", {image})
    if image not in files:
        return None
    try:
        return await asyncio.to_thread(Path(files[image]).read_bytes)
    except FileNotFoundError:
        # The cached cover may expire after lookup. The article pages are ready.
        return None


async def article(service, game: str, post_id: str):
    gid = GIDS[game]
    folder = service.store.path.parent / "news-images"
    if not re.fullmatch(r"\d{1,16}", post_id):
        raise ValueError("帖子编号无效")
    try:
        data = await asyncio.to_thread(
            api, BASE + "post/wapi/getPostFull", gids=gid, read=1, post_id=post_id
        )
    except ArticleDeleted:
        return "米游社帖子已删除。"
    except HTTPError as err:
        if err.code not in {403, 429}:
            raise
        return (
            f"米游社暂未提供帖子正文，可查看原文：\nhttps://www.miyoushe.com/{SLUGS[game]}/article/"
            + post_id
        )
    detail = data["post"]
    post = detail["post"]
    body = ArticleBody()
    content = post.get("content") or ""
    if content.startswith("{"):
        try:
            album = json.loads(content)
        except ValueError:
            album = {}
        for url in album.get("imgs") or []:
            body.handle_starttag("img", [("src", url)])
    if not body.markup:
        body.feed(content)
        body.restore_images(post.get("structured_content"))
    body.close()
    user = detail.get("user") or {}
    level = int((user.get("level_exp") or {}).get("level", 0))
    if not official_image(user.get("avatar_url", "")):
        user = {**user, "avatar_url": ""}
    images = body.images | {
        user.get("avatar_url") or "",
        f"https://img-static.mihoyo.com/level/level{level}.png",
    }
    stats = {
        k: (f"{v/10000:.2f}万" if isinstance(v, int) and v > 10000 else v)
        for k, v in (detail.get("stat") or {}).items()
    }
    data = {
        "data": {
            "post": {
                "subject": post["subject"],
                "images": post.get("images") or [],
                "post_id": post_id,
                "created_time": datetime.fromtimestamp(
                    int(post["created_at"]), CN
                ).strftime("%Y/%m/%d %H:%M:%S"),
            },
            "user": {**user, "level_exp": {"level": level}},
            "stat": stats,
            "forum": detail.get("forum"),
            "topics": detail.get("topics", []),
        },
        "dataConent": "".join(body.markup),
    }
    emoticons = await article_emotes(body.markup, gid, folder)
    media = await pictures(folder, images | set(emoticons.values()))
    data["dataConent"] = render_emotes(body.markup, emoticons, media)
    return MiaoView("newsArticle", {"game": game, "data": data, "newsImages": media})


def activity_warning(game: str, folder: Path, now: datetime) -> dict[str, list[dict]]:
    """Collect events that end within the next two days using the calendar feed."""
    folder.mkdir(exist_ok=True)
    raw = cached_json(SOURCES[game]["listData"], folder / (game + "-listData.json"))[
        "data"
    ]
    if game == "gs":
        rows = [
            row
            for section in raw.get("list", [])[1:2]
            for row in section.get("list", [])
            if "活动" in row.get("tag_label", "")
            and not re.search("传说任务|游戏公告", row.get("title", ""))
        ]
    else:
        rows = [
            row
            for group in raw.get("pic_list", [])[:1]
            for category in group.get("type_list", [])[:1]
            for row in category.get("list", [])
        ]
    result = {}
    for row in rows:
        try:
            end = datetime.fromisoformat(row["end_time"])
            end = end.astimezone(CN) if end.tzinfo else end.replace(tzinfo=CN)
        except (KeyError, TypeError, ValueError):
            continue
        seconds = (end - now).total_seconds()
        if not 0 < seconds < 172800:
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", row.get("title") or "")).strip()
        subtitle = html.unescape(
            re.sub(r"<[^>]+>", "", row.get("subtitle") or title)
        ).strip()
        if not subtitle:
            continue
        identity = str(row.get("ann_id") or subtitle) + "|" + end.isoformat()
        key = hashlib.sha256(identity.encode()).hexdigest()[:24]
        if key in result:
            continue
        days, rest = divmod(int(seconds), 86400)
        hours, rest = divmod(rest, 3600)
        minutes, secs = divmod(rest, 60)
        parts = [
            {
                "type": "text",
                "data": {"text": f"【{NAMES[game]}活动即将结束通知】\n活动:{subtitle}"},
            }
        ]
        url = row.get("img" if game == "sr" else "banner")
        if official_image(url) and (path := artwork(url, folder)):
            parts.append(
                {
                    "type": "image",
                    "data": {
                        "file": "base64://"
                        + base64.b64encode(Path(path).read_bytes()).decode()
                    },
                }
            )
        parts.append(
            {
                "type": "text",
                "data": {
                    "text": (
                        f"描述:{title}\n活动剩余时间:{days}天{hours}小时{minutes}分钟{secs}秒"
                        f"\n活动结束时间:{end:%Y-%m-%d %H:%M:%S}"
                    )
                },
            }
        )
        result[key] = parts
    return result


def activity_updates(warnings: dict, day: str, last: str) -> list:
    """Record each successful notice before proceeding to the next event."""
    if last == day:
        return []
    prefix = day + "/"
    sent = set(last[len(prefix) :].split(",")) if last.startswith(prefix) else set()
    pending = [(key, parts) for key, parts in warnings.items() if key not in sent]
    updates = []
    for index, (key, parts) in enumerate(pending, start=1):
        sent.add(key)
        cursor = day if index == len(pending) else prefix + ",".join(sorted(sent))
        updates.append((cursor, parts))
    return updates
