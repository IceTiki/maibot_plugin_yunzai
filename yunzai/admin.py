"""Owner settings and host-management equivalents for the independent plugin."""

from __future__ import annotations

import json
import os
import re
from html import escape
from typing import Any

from .media import MiaoView, ROOT
from .store import Store

SCHEMA = json.loads((ROOT / "engine/settings.json").read_text(encoding="utf8"))
FIELDS = {
    name: item for group in SCHEMA.values() for name, item in group["cfg"].items()
}
LABELS = {item["key"]: field for field, item in FIELDS.items()}
PROFILE_SERVER_CODE = r"[0-4]{1,3}"
NUMBER_LIMITS = {
    "role_char_info_source": (1, 4),
    "artis_number": (4, 100),
    "rank_number": (5, 30),
    "group_rank_limit": (1, 5),
    "original_pic": (0, 4),
    "render_scale": (50, 200),
    "comma_group": (1, 999),
}
HOST_HELP = {
    "开机": "请在 MaiBot 容器管理中启动宿主。",
    "重启": "请在 MaiBot 容器管理中重启宿主。",
    "关机": "请在 MaiBot 容器管理中停止宿主。",
    "停机": "请在 MaiBot 容器管理中停止宿主。",
    "停止": "请在 MaiBot 容器管理中停止宿主。",
    "更新": "请在 MaiBot 部署目录更新宿主镜像，再通过编排服务重新创建容器。",
    "喵喵更新": "请更新独立插件的固定规则版本，回放角色样例并重建部署镜像。",
    "喵喵更新图像": "请使用 engine/assets.py 安装固定版本的喵喵素材。扩展图包由服主导入素材目录。",
    "喵喵图像更新": "请使用 engine/assets.py 安装固定版本的喵喵素材。扩展图包由服主导入素材目录。",
}
# Aliases derived from the install map in TRSS-Yunzai d94cb7f.
TRSS_PLUGIN_ALIASES = (
    "Atlas",
    "genshin",
    "DF",
    "ws",
    "TRSS",
    "miao",
    "Philia",
    "Guoba",
    "yenai",
    "flower",
    "xianyu",
    "earth-k",
    "useless",
    "StarRail",
    "xiaoyao-cvs",
    "trss-xianxin",
    "Telegram",
    "Discord",
    "WeChat",
    "QQBot",
    "Route",
    "ICQQ",
    "KOOK",
    "Secluded",
)
PLUGIN_ALIAS = "|".join(re.escape(name) for name in TRSS_PLUGIN_ALIASES)
PLUGIN_SUFFIX = r"(?:-[Pp]lugin)?"
UPDATE_MODIFIERS = r"(?:安?静)?(?:强制)?"
INSTALL_COMMAND = rf"安装(?:插件|{PLUGIN_ALIAS}){PLUGIN_SUFFIX}"
UPDATE_COMMAND = (
    rf"(?:全部{UPDATE_MODIFIERS}更新|"
    rf"{UPDATE_MODIFIERS}更新(?:(?:{PLUGIN_ALIAS}){PLUGIN_SUFFIX})?)"
)
UPDATE_LOG_COMMAND = rf"更新日志(?:(?P<repository>{PLUGIN_ALIAS}){PLUGIN_SUFFIX})?"
SEND_LOG_COMMAND = r"(?:运行|错误)*日志(?P<log_filter>[^\r\n]*)"
PATTERN = (
    r"^#(?:喵喵设置.{0,40}|版本|喵喵(?:更新日志|(?:强制)?(?:更新图像|图像更新|更新))"
    rf"|开机|重启|关机|停机|停止|{INSTALL_COMMAND}|{UPDATE_COMMAND}"
    rf"|{UPDATE_LOG_COMMAND}|{SEND_LOG_COMMAND})$"
)

ACCOUNT_ADMIN = r"(?:用户统计|(?:刷新|重置)用户(?:缓存|统计|[cC][kK])|删除(?:无效|失效)(?:用户|[cC][kK]))"
PATTERN += r"|^#" + ACCOUNT_ADMIN + "$|^#喵喵api$"


def version_report() -> MiaoView:
    manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf8"))
    host = manifest["host_application"]
    low, high = host["min_version"], host["max_version"]
    compatible = low if low == high else f"{low}–{high}"
    rules = json.loads((ROOT / "engine/version.json").read_text(encoding="utf8"))[0]
    details = [
        f"MaiBot 兼容版本 {compatible}",
        f'固定喵喵规则 {rules["version"]} · #喵喵版本 查看喵喵更新记录',
        "版本资料来源为插件包清单与包内喵喵更新日志",
    ]
    return MiaoView(
        "version",
        {
            "packageName": manifest["name"],
            "packageChangelogs": [
                {
                    "version": manifest["version"],
                    "logs": [{"title": escape(line), "logs": []} for line in details],
                }
            ],
            "versionFallback": "\n".join(
                [f'{manifest["name"]} {manifest["version"]}', *details]
            ),
        },
    )


def miao_api_status() -> str:
    """Check only the token configured by the operator against the fixed TLS origin."""
    from urllib.parse import urlencode
    from urllib.request import build_opener
    from .gacha_link import DirectOnly

    qq, token = os.getenv("YUNZAI_MIAO_API_QQ", ""), os.getenv(
        "YUNZAI_MIAO_API_TOKEN", ""
    )
    if not qq or not token:
        return "未正确填写miaoApi token，请检查宿主的喵喵 API 配置"
    if not qq.isdecimal() or not re.fullmatch(r"[A-Za-z0-9_-]{32}", token):
        return "miaoApi token格式错误"
    url = "https://miao.games/api/info?" + urlencode({"qq": qq, "token": token})
    try:
        with build_opener(DirectOnly()).open(url, timeout=10) as response:
            data = json.loads(response.read(65536))
        if data.get("status") != 0 or not isinstance(data.get("msg"), str):
            return "token检查错误，请求失败"
        return data["msg"].replace(token, "[已隐藏]")[:1500]
    except (OSError, ValueError, TypeError):
        return "喵喵 API 查询失败，请检查服务连通性与授权"


class Admin:
    def __init__(self, store: Store):
        self.store = store
        with store.connection(True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS admin_options(name TEXT PRIMARY KEY,value TEXT)"
            )
            self.overrides = {
                name: json.loads(value)
                for name, value in db.execute("SELECT name,value FROM admin_options")
            }

    def value(self, config: Any, field: str):
        return self.overrides.get(field, getattr(config, field, FIELDS[field]["def"]))

    def command(self, config: Any, cmd: str, owner: bool):
        if cmd == "版本":
            return version_report()
        if cmd == "喵喵更新日志":
            return MiaoView("version", {})
        if match := re.fullmatch(UPDATE_LOG_COMMAND, cmd):
            repository = match["repository"]
            if repository == "miao":
                return MiaoView("version", {})
            if repository:
                return f"请查看 {repository} 项目对应版本的公开更新记录。"
            return (
                "请查看 MaiBot 对应发布版本的公开更新记录。发送 #版本 可查看插件版本。"
            )
        if not owner:
            return "只有主人可以使用此命令"
        if cmd.startswith("喵喵强制"):
            cmd = "喵喵" + cmd.removeprefix("喵喵强制")
        if cmd in HOST_HELP:
            return HOST_HELP[cmd]
        if re.fullmatch(INSTALL_COMMAND, cmd):
            return "请使用 MaiBot 的插件目录安装兼容的 MaiBot 插件。"
        if re.fullmatch(UPDATE_COMMAND, cmd):
            if cmd.startswith("全部"):
                return "请在部署端分别更新 MaiBot 宿主镜像和各 MaiBot 插件。"
            if not cmd.endswith("更新"):
                return "请在部署端更新对应的 MaiBot 插件。"
            return HOST_HELP["更新"]
        if match := re.fullmatch(SEND_LOG_COMMAND, cmd):
            kind = "错误" if "错误" in cmd else "运行"
            log_filter = match["log_filter"]
            if not log_filter:
                return f"请在部署控制台查看 MaiBot 宿主{kind}日志。"
            mode = "指定条数" if re.search(r"[0-9]", log_filter) else "关键词"
            return f"请在部署控制台按{mode}查看 MaiBot 宿主{kind}日志。"
        text = cmd.removeprefix("喵喵设置").strip()
        if text:
            key = next(
                (
                    k
                    for k in sorted(LABELS, key=len, reverse=True)
                    if text.startswith(k)
                ),
                None,
            )
            if key is None:
                return "未找到该设置，请发送 #喵喵设置 查看可用选项"
            field = LABELS[key]
            raw = text[len(key) :].strip()
            setting_type = FIELDS[field].get("type")
            if setting_type == "str":
                val = raw or FIELDS[field]["def"]
                if not re.fullmatch(PROFILE_SERVER_CODE, val):
                    return "请输入一至三位 0–4 的服务编号"
            elif setting_type == "num":
                if not re.fullmatch(r"[0-9]{1,3}", raw):
                    return "请在设置项后输入数字"
                lower, upper = NUMBER_LIMITS[field]
                number = int(raw)
                if number == 0 and field in {
                    "artis_number", "rank_number", "comma_group", "render_scale"
                }:
                    number = FIELDS[field]["def"]
                val = min(upper, max(lower, number))
            else:
                val = "关闭" not in raw
            with self.store.connection(True) as db:
                db.execute(
                    "INSERT OR REPLACE INTO admin_options VALUES(?,?)",
                    (field, json.dumps(val)),
                )
            self.overrides[field] = val
        return MiaoView("settings", {"cfg": {k: self.value(config, k) for k in FIELDS}})
