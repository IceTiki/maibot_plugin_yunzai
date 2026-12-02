# 麦麦云崽

这是面向 MaiBot 1.3.18 和 SDK 2.19.0 的独立 QQ 插件开发版。MaiBot 注册指令、管理会话和持久化数据。Node.js 在本地运行固定版本的喵喵规则和模板，Chromium 截取原尺寸图片。角色卡片、戳一戳、三款游戏便笺、角色面板、伤害、圣遗物、面板列表、图鉴、天赋、命座、抽卡记录与统计、卡池资料和帮助都走这个入口。

本版与固定版本原版的逐项差异、已排除功能及验收边界见 [完整差异对照](docs/differences.md)。

## 交付清单

- [x] MaiBot 可独立加载插件，通过 SnowLuma 收发 QQ 消息。安装好固定版本规则与素材后，可脱离旧云崽进程运行。
- [x] 已核对原版 183 个入口。其中 161 个在插件内实现或提供等效行为，20 个交给宿主管理，2 个按约定排除。实际行为见差异对照。
- [x] 已通过 SnowLuma 验证代表性帮助图、角色面板、伤害、圣遗物、图鉴和群排行。词条已验证新增、查询和删除。
- [ ] 「米游社设备登记（暂缓）」独立插件尚未实现 getFp 指纹申请、缓存和请求头传递。`miyoushe_device_id` 与 `miyoushe_device_fp` 均为空字符串占位，填写后也不会用于请求。体力和角色卡片的在线成功出图仍待验证。
- [ ] 订阅重启后的首次自然资讯投递仍待验证。

安装和单群迁移见下文。验证方法与覆盖范围见 [验收表](docs/parity.md)。

## 安装开发版

需要 Python 3.12 或 3.13、Node.js 20 或更新版本、Git、Chromium 或 Chrome。将项目放在 MaiBot 插件目录下独立的 `tiki.yunzai` 文件夹中。在插件根目录使用宿主的 Python 环境执行以下命令。将示例中的路径替换为自己的固定版本喵喵源码仓库。

```sh
python -m pip install -r requirements.txt
python engine/build.py --checkout /path/to/miao-plugin
python engine/assets.py --checkout /path/to/miao-plugin
python engine/assets.py --game-plugin genshin --checkout /path/to/genshin
npm ci --prefix engine --omit=dev --ignore-scripts
```

规则和图片均取自提交 `01c3e7aa4582d34132ac548417ac2e09412b9638`。规则安装会校验归档的内容摘要。静态素材安装后位于 `engine/visuals`，可以独立运行。已有素材也可以通过 `YUNZAI_MIAO_RESOURCES` 指向资源根目录，该目录直接包含 `common`、`character`、`help` 和 `meta-gs` 等子目录。额外安装的 `profile/normal-character` 和 `profile/super-character` 立绘随该资源目录读取。战绩、消费统计、便笺等模板及素材取自 genshin 提交 `0290a17cd42c52671e3130fe4a0a5aa38a64faa4`，也可用 `YUNZAI_GENSHIN_RESOURCES` 指向该版本的 resources 目录。渲染时校验所用上游模板和图表库的 SHA-256。帮助图读取素材目录下的 `help/theme`，由 `help_themes`、`help_theme_exclude`、`help_columns` 和 `help_column_width` 控制。使用 `YUNZAI_CHROMIUM` 指定浏览器可执行文件。喵喵的 MIT 许可随规则保留。上述 genshin 提交没有附带 LICENSE，安装脚本从服主提供的固定检出读取并校验所需文件，插件代码包不附带该仓库的美术和模板。

主人私聊使用 `#喵喵api` 时，读取宿主环境中的 `YUNZAI_MIAO_API_QQ` 和 `YUNZAI_MIAO_API_TOKEN`。

面板默认读取素材根目录下的 `profile`。多个只读图库可通过 `YUNZAI_PANEL_GALLERY_SOURCES` 配置。各项都在同一个素材根目录内，Linux 用 `:` 分隔，Windows 用 `;` 分隔。每个图库可含 `normal-character` 和 `super-character`。

剧诗角色列表默认查询 nanoka.cc。主人可发送 `#喵喵设置幻想数据库2` 切换到 BWiki。编号 1 至 4 分别对应 HomDGCat、BWiki、hakush.in 和 nanoka.cc。设置和缓存跨重启保留，旧喵喵的 `roleCharInfoSource` 可随设置迁入。

公开展柜可用 `profile_server` 和 `sr_profile_server` 选择服务。两项默认都是 `"0"`（自动）。填写一至三位数字，依次指定国服、B服、外服。省略的位置沿用首位，例如 `"23"` 等同于 `"232"`。主人也可通过 `#喵喵设置面板服务332` 和 `#喵喵设置星铁面板服务224` 保存覆盖配置。

| 游戏 | 1 | 2 | 3 | 4 |
| --- | --- | --- | --- | --- |
| 原神 | 喵 API | Enka | MiniGG | Hutao |
| 星铁 | 喵 API | Mihomo | Avocado | EnkaHSR |

编号 1 读取同一组喵 API 授权变量。迁移旧服设置时，也会导入旧喵喵的面板服务编号，数据库里已有的主人设置优先。

容器部署可在准备好静态素材后运行以下命令。构建时须传入实际部署的兼容宿主镜像，无法连接上游源码仓库时可预先生成规则归档。

```sh
python engine/build.py --checkout /path/to/miao-plugin --export-archive engine/miao-source.zip
docker build --build-arg MAIBOT_IMAGE=<宿主镜像名> -t maibot-yunzai:dev .
```

镜像中插件位于 `/opt/maibot-yunzai`。若宿主用卷覆盖整个 `/MaiMBot/plugins`，在该卷内添加指向 `/opt/maibot-yunzai` 的 `tiki.yunzai` 符号链接。插件数据目录须可写并持久化。可在运行时将喵喵与 genshin 静态资源分别只读挂载至 `/opt/maibot-yunzai/engine/visuals` 和 `/opt/maibot-yunzai/engine/genshin-visuals`。按 `config.example.toml` 设置首批试用的 QQ 群和用户。通用帮助由宿主管理，`#喵喵帮助` 始终可用。

### 自定义帮助

在插件配置中将 `help_config_path` 指向本地 JSON 或旧帮助 JS 文件。JSON 可包含 `helpCfg` 和 `helpList`。旧 JS 支持 `export const helpCfg = {...}` 和 `export const helpList = [...]` 的静态写法，也兼容旧版把菜单数组命名为 `helpCfg`。可直接复用素材目录中的 `help/help-cfg.js` 或 `help/help-list.js`，以及素材目录旁 `config/help.js` 中的静态设置。用 `help_config_path` 指定的文件替代旁边的 `config/help.js`。

菜单分组使用 `group` 和 `list`，组内各条使用 `icon`、`title` 和 `desc`。为分组填写 `auth: "master"` 后，仅机器人主人可见。扩展主题放在 `help/theme/<主题名>/`，使用 `main.png`、可选的 `bg.jpg`、`config.json` 中的 `style` 对象或旧 `config.js` 的静态 `export const style`。支持颜色、文字阴影和面板模糊等原版已知字段。显式设置的主题、排除列表、列数、列宽和背景模糊优先。旧 JS 按数据读取，含导入、函数或动态表达式的文件会回退到可用静态设置或内置菜单。

## 数据迁移

重跑旧快照会保留现存推送订阅的游标。在支持迁移记录的版本关闭群订阅，后续重跑旧快照仍会保持关闭状态。更早版本中已关闭且没有迁移记录的订阅，首次重跑时会按旧快照导入。

只迁指定 QQ 群时，用 `--group-only` 先预演：

```shell
python migrate.py /snapshot/data --account BOT_ACCOUNT --group-only GROUP_ID --settings-root /snapshot --rank-snapshot /snapshot/ranks.json
```

此模式迁入该群的词条及其群目录内的本地媒体、公告/资讯/到期活动订阅、群设置和排行。排行包含开关、起算时间和成员记录。群设置仅取 `GROUP_ID` 与 `BOT_ACCOUNT:GROUP_ID` 两层。目标群沿用目标库的默认值。若旧服默认层含权限或功能开关，请核对两端，将需要保留的差异写到该群专属层。推送时间等机器人级设置、排行 UID 与 QQ 归属、全局词条及各类个人数据均在单群迁移范围外。

`--settings-root` 与 `--rank-snapshot` 按需提供。单群模式禁止 `--with-credentials`、`--simulation-snapshot` 和 `--status-snapshot`。确认预演后加 `--database` 写入目标库。

对云崽的 `data` 一致性快照先执行预演。省略目标库时，迁移只写临时库并列出处理的数量。

旧版迁移工具曾按 UID 首位判断区服。用相同快照与 `--with-credentials` 重跑时，新版会纠正原神、星铁及绝区零已知国际服号段，并报告「凭据区服修正」条数。修复需有旧迁移记录、原密钥及与快照逐字节相同的现存凭据。旧记录无法区分当时导入和当时已存在的同值凭据；两者在区服相同地标错时都会修正。

```sh
python migrate.py /snapshot/data --account <适配器中实际的account_id>
```

正式迁移时添加 `--database /path/to/plugin-data/game.sqlite3`。仅在需要迁移账号凭据时添加 `--with-credentials`。插件使用同目录的 `accounts.key` 加解密 Cookie，备份和恢复时应与数据库一起保存。抽卡文件按账号、游戏、UID、记录 ID 去重，失败会回滚数据库事务。词条迁移会一并导入 messageJson 里的本地图片、语音和视频。可用 `--settings-root /snapshot` 导入同一部署的群级设置、喵喵已支持的布尔和数字设置、角色别名及公告、资讯订阅，用 `--rank-snapshot ranks.json` 导入群排行。可在快照对应的 Valkey 实例上运行 `python tools/export_ranks.py ranks.json valkey-cli` 生成专用快照。新导出的排行快照包括旧服已登记的 QQ 与 UID 关联，供按当前群成员刷新排行。迁移月度札记会保留原始数字供年度统计使用。迁移后重载插件以刷新群设置缓存。迁移会记住已处理的面板、绑定、记录和凭据，重试时保留用户后来的更新与删除。使用旧版工具导入后、在首次写入迁移记录前发生的删除无法追溯。

从静止 Valkey 快照可选导出单个机器人的状态历史。截止日不纳入导出，日期沿用旧服标签。

```sh
python tools/export_ranks.py --kind status --account BOT --before YYYY-MM-DD status.json valkey-cli
python migrate.py /snapshot/data --account BOT --status-snapshot status.json
```

第二条默认预演。正式导入时添加目标数据库参数。主人查询该机器人状态时，可在新端收发量旁查看旧端事件数与发送尝试数。旧端按群、用户的汇总跨机器人，分段与收发口径也不同，因此只导出机器人逐日总事件数。快照不读取聊天内容，重复导入不会重复累计。

模拟十连的保底、命定值和每日额度保存在旧 Valkey 中。针对同一份静止快照执行以下命令，可将尚在 14 天有效期内的群及私聊记录导入。第二条命令在临时库预演；正式切换时加入前文的目标库参数。重复导入会保留独立版中已有的抽取进度。快照应保存在服主私有目录中。

```sh
python tools/export_ranks.py --kind simulations wishes.json valkey-cli
python migrate.py /snapshot/data --account <account_id> --simulation-snapshot wishes.json
```

## 验证与切换

```sh
python -m unittest discover -s tests -v
```

测试使用角色快照和[生成的合成祈愿记录](tests/fixtures/generate_gacha_fixture.py)，覆盖多池导入、重复导入、账号与会话隔离、异常事务回滚、原版数值对照，以及通过 SDK 指令生成并发送 PNG。各模块的验收样例、剩余差异与宿主管理入口见 [功能对照](docs/parity.md)。[固定版本声明清单](docs/upstream-entries.json) 保留注册条件和原文件行号。

QQ 适配范围为 SnowLuma。已验证消息图片回读、JSON 附件经适配器进入插件及重复导入去重。帮助页按已接入的指令展示。社区持有率、深渊与幽境使用率、深渊配队与分层、剧诗、邦布和七圣查询已使用原版素材出图。高级面板、宿主管理与在线验收边界见逐项差异对照。

试运行可先限定测试群。完成逐项对照后，再让旧服务释放同名指令，并扩大新插件的群范围。如需回退，禁用新插件并让旧服务恢复接收原指令，保留两个数据目录供核对。

## 来源

喵喵模板、展示逻辑和计算规则来自固定版本的 miao-plugin，许可文本随 `engine/LICENSE.miao` 提供。独立版 art-template 及许可位于 `engine/vendor`。本项目代码使用 MIT 许可。游戏美术和字体沿用原资源目录及各自的授权，静态素材与个人数据均排除在源码版本管理之外。
