"""Run fixed game rules and render escaped, offline HTML cards."""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def calculate(operation: str, **kwargs: Any) -> Any:
    """Evaluate a single structured request with the pinned upstream calculator."""
    if not (ROOT / "engine/runtime/REVISION").exists() or not shutil.which("node"):
        raise ValueError("计算器未安装，请服主按 README 安装 Node.js 和规则包")
    result = subprocess.run(
        ["node", str(ROOT / "engine/run.mjs")],
        input=json.dumps(
            {"operation": operation, **kwargs}, ensure_ascii=False
        ).encode(),
        capture_output=True,
        timeout=25,
    )
    if result.returncode:
        raise ValueError("计算失败，请检查规则依赖及角色的装备和天赋")
    return json.loads(result.stdout)["result"]


def browser() -> str:
    for path in (
        os.getenv("YUNZAI_CHROMIUM"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ):
        if path and Path(path).is_file():
            return path
    raise ValueError("未找到 Chromium，请配置 YUNZAI_CHROMIUM")


@dataclass
class MiaoView:
    mode: str
    values: dict[str, Any]


def asset_bytes(relative: str, *, genshin: bool = False) -> bytes:
    """Load an installed game image within the configured resource directory."""
    env, directory = (
        ("YUNZAI_GENSHIN_RESOURCES", "genshin-visuals")
        if genshin
        else ("YUNZAI_MIAO_RESOURCES", "visuals")
    )
    root = Path(os.getenv(env, ROOT / "engine" / directory)).resolve()
    path = (root / relative).resolve()
    if (
        not path.is_relative_to(root)
        or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}
        or not path.is_file()
    ):
        raise ValueError("未找到对应的游戏图片素材")
    return path.read_bytes()


def render_miao(view: MiaoView) -> bytes:
    """Render a single image with a pinned template."""
    return _render_miao(view, paged=False)[0]


def render_news_pages(view: MiaoView) -> list[bytes]:
    """Render a news card as ordered JPEG screenshots in the original page layout."""
    if view.mode not in {"newsList", "newsArticle"}:
        raise ValueError("分页截图仅用于资讯模板")
    return _render_miao(view, paged=True)


def _render_miao(view: MiaoView, *, paged: bool) -> list[bytes]:
    resources = Path(
        os.getenv("YUNZAI_MIAO_RESOURCES", ROOT / "engine/visuals")
    ).resolve()
    if not (resources / "common/common.css").is_file():
        raise ValueError("未找到喵喵素材，请服主安装原版资源或配置素材目录")
    with tempfile.TemporaryDirectory(prefix="maibot-miao-") as tmp:
        output = Path(tmp) / ("result.jpg" if paged else "result.png")
        request = {
            **view.values,
            "operation": "render",
            "mode": view.mode,
            "browserPath": browser(),
            "output": str(output),
            "newsPages": paged,
        }
        result = subprocess.run(
            ["node", str(ROOT / "engine/run.mjs")],
            env={**os.environ, "YUNZAI_MIAO_RESOURCES": str(resources)},
            input=json.dumps(request, ensure_ascii=False).encode(),
            capture_output=True,
            timeout=45,
        )
        if result.returncode:
            raise ValueError(
                "喵喵模板出图失败，请服主检查素材和浏览器"
            ) from RuntimeError(result.stderr.decode(errors="replace")[:1500])
        metadata = json.loads(result.stdout).get("result", {})
        original = metadata.get("originalArt")
        if original and not original.startswith("file:"):
            from urllib.parse import unquote

            view.values["originalArt"] = unquote(original.lstrip("/"))
        view.values.pop("galleryPayload", None)
        if not paged:
            return [output.read_bytes()]
        count = metadata.get("pageCount")
        if type(count) is not int or count < 1:
            raise ValueError("资讯分页截图为空")
        return [
            output.with_name(f"{output.stem}-{index}.jpg").read_bytes()
            for index in range(1, count + 1)
        ]


def card(title: str, subtitle: str, rows: list[tuple[str, str]]) -> bytes:
    """Render only local markup. Escape all labels and values from users and APIs."""
    escape = lambda text: html.escape(str(text))
    body = "".join(
        f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in rows
    )
    page = f"""<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
    content="default-src 'none';style-src 'unsafe-inline'"><style>
    *{{box-sizing:border-box}}html,body{{margin:0;background:#193734;color:#fff}}
    body{{padding:34px;font:19px 'Noto Sans CJK SC','Microsoft YaHei',sans-serif}}
    h1{{margin:0;font-size:36px}}p{{color:#c1ddd3;margin:8px 0 24px}}
    table{{width:100%;border-collapse:collapse;background:#f8f5ed;color:#203733}}
    th,td{{padding:10px 14px;text-align:left;border-bottom:1px solid #ccd9ce;overflow-wrap:anywhere}}
    th{{width:35%;color:#346158}}</style><h1>{escape(title)}</h1><p>{escape(subtitle)}</p><table>{body}</table>"""
    with tempfile.TemporaryDirectory(prefix="maibot-card-") as temp:
        directory = Path(temp)
        source = directory / "card.html"
        source.write_text(page, encoding="utf-8")
        dest = directory / "card.png"
        args = [
            browser(),
            "--headless",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-background-networking",
            f"--user-data-dir={directory / 'browser'}",
            f"--screenshot={dest}",
            f"--window-size=800,{max(350,200+sum(58+28*(len(str(v))//29) for _,v in rows))}",
        ]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")
        subprocess.run(
            [*args, source.as_uri()],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={**os.environ, "XDG_CONFIG_HOME": temp, "XDG_CACHE_HOME": temp},
            timeout=25,
            check=True,
        )
        result = dest.read_bytes()
        if not result.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("浏览器未输出图片")
        return result
