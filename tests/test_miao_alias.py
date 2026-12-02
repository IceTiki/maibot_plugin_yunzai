"""Exercise fixed-version Miao alias commands and legacy alias files."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from yunzai.aliases import MIAO_PATTERN, add, command, import_miao_aliases, miao_command
from yunzai.legacy import import_settings
from yunzai.store import Store
from yunzai.transport import Target


class MiaoAliasTests(unittest.IsolatedAsyncioTestCase):
    bot = "90001"
    target = Target("qq", bot, "90002", "80001", "", "group")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "state.sqlite")

    def command(self, action: str, target: Target | None = None):
        return miao_command(self.store, target or self.target, "喵喵别名" + action)

    def test_grammar_matches_ten_commands_without_claiming_extra_tokens(self):
        for suffix in (
            "帮助",
            "原神设置 刻晴 别称",
            "崩铁设置 海瑟音 别称",
            "设置 刻晴 别称",
            "原神删除 别称",
            "星铁删除 别称",
            "删除 别称",
            "列表",
            "原神列表",
            "崩铁列表",
        ):
            with self.subTest(suffix=suffix):
                self.assertRegex("喵喵别名" + suffix, "^" + MIAO_PATTERN + "$")
        self.assertIn("角色名可输入标准名或已有别名", self.command(""))
        self.assertEqual(self.command("帮助"), self.command(""))
        for suffix in (
            "原神帮助",
            "原神",
            "列表 1",
            "删除",
            "设置 刻晴",
            "设置 刻晴 a b",
        ):
            self.assertIsNone(self.command(suffix))

    def test_ordinary_members_and_private_sessions_share_a_bot_alias(self):
        private = Target("qq", self.bot, "90003", "", "", "private")
        other_bot = Target(
            "qq", "90004", self.target.user, self.target.group, "", "group"
        )
        self.assertEqual(self.command("设置 阿晴 KeQingX"), "刻晴：KeQingX 添加成功。")
        self.assertEqual(
            self.command("原神设置 keqingx Further", private),
            "刻晴：Further 添加成功。",
        )
        self.assertEqual(
            self.command("原神设置 琴 KEQINGX"),
            "别名「KEQINGX」已被角色「刻晴」使用，请更换别名",
        )
        self.assertEqual(self.command("原神删除 kEqInGx"), "别名「kEqInGx」删除成功")
        self.assertIn("Further", self.command("原神列表", private))
        self.assertEqual(self.command("原神列表", other_bot), "暂无原神自定义别名")

    async def test_cross_game_ambiguity_and_separate_ordered_list_responses(self):
        self.assertEqual(
            self.command("原神设置 10000042 Same"), "刻晴：Same 添加成功。"
        )
        self.assertEqual(self.command("崩铁设置 1410 SAME"), "海瑟音：SAME 添加成功。")
        self.assertIn("均存在", self.command("设置 same Next"))
        self.assertIn("均存在", self.command("删除 same"))
        listing = [line async for line in self.command("列表")]
        self.assertEqual(
            listing,
            ["【原神自定义别名】\n刻晴：Same", "【星铁自定义别名】\n海瑟音：SAME"],
        )
        self.assertEqual(self.command("崩铁删除 same"), "别名「same」删除成功")
        self.assertEqual(self.command("设置 same Next"), "刻晴：Next 添加成功。")
        self.assertIn("预设", self.command("原神删除 阿晴"))
        self.assertIn("避免与角色ID冲突", self.command("原神设置 刻晴 123"))
        self.assertIn("不能包含逗号、冒号或空格", self.command("原神设置 刻晴 甲，乙"))

    def test_migration_preserves_manual_overrides_and_existing_edits_on_retry(self):
        configuration = self.root / "plugins/miao-plugin/config"
        configuration.mkdir(parents=True)
        gs = configuration / "alias_gs.cfg"
        gs.write_text(
            "阿晴：OldAlias, 忽略逗号后的空白\n"
            "无效行\n"
            "OldAlias: Second\n"
            "琴：阿晴，LOCAL\n"
            "不存在的角色：Broken\n",
            encoding="utf-8-sig",
        )
        (configuration / "alias_sr.cfg").write_text("海瑟音: Hysi\n", encoding="utf-8")
        self.assertEqual(self.command("原神设置 刻晴 Local"), "刻晴：Local 添加成功。")
        self.assertEqual(import_miao_aliases(self.store, self.bot, self.root), 5)
        self.assertIn("琴：阿晴", self.command("原神列表"))
        self.assertIn("刻晴：Local，OldAlias", self.command("原神列表"))
        self.assertIn("海瑟音：Hysi", self.command("星铁列表"))
        self.assertEqual(self.command("原神设置 阿晴 New"), "琴：New 添加成功。")
        self.assertEqual(self.command("原神删除 oldalias"), "别名「oldalias」删除成功")
        self.assertEqual(import_miao_aliases(self.store, self.bot, self.root), 0)
        self.assertNotIn("OldAlias", self.command("原神列表"))
        self.assertNotIn("Broken", self.command("原神列表"))

    def test_miao_commands_cannot_delete_aliases_from_genshins_permission_flow(self):
        self.assertEqual(
            add(self.store, self.target, "gs", "刻晴", "GenshinAlias"),
            "设置别名成功：GenshinAlias",
        )
        self.assertEqual(
            self.command("原神设置 刻晴 MiaoAlias"), "刻晴：MiaoAlias 添加成功。"
        )
        self.assertNotIn("GenshinAlias", self.command("原神列表"))
        self.assertIn("不存在", self.command("原神删除 genshinalias"))
        self.assertIn("已拥有", self.command("原神设置 刻晴 genshinalias"))
        self.assertIn("设置失败", add(self.store, self.target, "gs", "琴", "miaoalias"))
        scope = "account:" + self.bot
        self.assertEqual(self.store.alias(scope, "gs", "GenshinAlias"), "刻晴")
        self.assertEqual(self.store.alias(scope, "gs", "MiaoAlias"), "刻晴")
        genshin = command(
            self.target, self.store, "gs", "刻晴别名", False, False, 2, None
        )
        self.assertIn("GenshinAlias", genshin.messages[1])
        self.assertNotIn("MiaoAlias", genshin.messages[1])
        self.assertIn(
            "不能删除",
            command(
                self.target, self.store, "gs", "删除别名MiaoAlias", True, False, 2, None
            ),
        )

    def test_settings_import_shares_case_insensitive_receipts_and_management(self):
        miao = self.root / "plugins/miao-plugin/config/alias_gs.cfg"
        genshin = self.root / "plugins/genshin/config/role.name.yaml"
        miao.parent.mkdir(parents=True)
        genshin.parent.mkdir(parents=True)
        miao.write_text("刻晴：Old,Local,PriorDeleted\n", encoding="utf-8")
        genshin.write_text(
            "琴:\n  - OLD\n  - GenshinOnly\n  - LOCAL\n  - PRIORDELETED\n",
            encoding="utf-8",
        )
        scope = "account:" + self.bot
        self.store.alias(scope, "gs", "local", "凝光")
        with self.store.connection(True) as db:
            db.execute("CREATE TABLE migration_receipts(key TEXT PRIMARY KEY)")
            db.execute(
                "INSERT INTO migration_receipts VALUES(?)",
                (
                    json.dumps(
                        ["miao-alias", scope, "gs", "priordeleted"],
                        separators=(",", ":"),
                    ),
                ),
            )
        counts = import_settings(self.store, self.bot, self.root)
        self.assertEqual((counts["喵喵别名新增"], counts["角色别名新增"]), (1, 1))
        for spelling in ("Old", "OLD", "old"):
            self.assertEqual(self.store.alias(scope, "gs", spelling), "刻晴")
        for spelling in ("local", "LOCAL"):
            self.assertEqual(self.store.alias(scope, "gs", spelling), "凝光")
        self.assertEqual(self.store.alias(scope, "gs", "PriorDeleted"), "PriorDeleted")
        self.assertIn("不存在", self.command("原神删除 GenshinOnly"))
        self.assertEqual(self.store.alias(scope, "gs", "genshinonly"), "琴")
        self.assertIn(
            "别名成功",
            command(
                self.target,
                self.store,
                "gs",
                "删除别名GenshinOnly",
                True,
                False,
                2,
                None,
            ),
        )
        self.assertEqual(self.command("原神删除 old"), "别名「old」删除成功")
        retried = import_settings(self.store, self.bot, self.root)
        self.assertEqual((retried["喵喵别名新增"], retried["角色别名新增"]), (0, 0))
        self.assertEqual(self.store.alias(scope, "gs", "OLD"), "OLD")
        self.assertEqual(self.store.alias(scope, "gs", "GenshinOnly"), "GenshinOnly")
        self.assertIn("local", self.command("原神列表"))

    @unittest.skipUnless(
        os.getenv("MIAO_REFERENCE") and shutil.which("node"),
        "Set MIAO_REFERENCE to the pinned miao-plugin checkout for reference replay",
    )
    async def test_replay_the_fixed_javascript_against_the_same_operations(self):
        project = Path(__file__).resolve().parents[1]
        reference = Path(os.environ["MIAO_REFERENCE"])
        cases = [
            "#喵喵别名原神设置 刻晴 Mixed",
            "#星铁喵喵别名崩铁设置 海瑟音 MIXED",
            "#喵喵别名设置 mixed 不可确定",
            "#喵喵别名删除 mixed",
            "#喵喵别名列表",
            "*喵喵别名原神设置 mixed Further",
            "#喵喵别名崩铁删除 mixed",
            "#喵喵别名原神删除 阿晴",
            "#喵喵别名原神设置 不存在的角色 Test",
            "#喵喵别名原神设置 刻晴 12345",
        ]
        script = r"""
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'

const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const root = input.root
fs.mkdirSync(path.join(root, 'config'), { recursive: true })
const lodash = createRequire(path.join(input.project, 'engine/package.json'))('lodash')
const index = JSON.parse(fs.readFileSync(path.join(input.project, 'engine/card-aliases.json')))
const stores = {}
const Meta = {
  create(game) {
    return stores[game] ??= {
      data: index[game].chars,
      alias: { ...index[game].aliases },
      getId(name) {
        const key = String(name).trim().toLowerCase()
        return this.data[key] ? key : this.alias[key]
      },
      getIds() { return Object.keys(this.data) }
    }
  },
  getId(game, _kind, name) { return this.create(game).getId(name) }
}
const fixtureFs = { ...fs, watchFile() {}, watch: () => ({ on() {} }) }
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const load = (file, key, args) => new AsyncFunction(
  ...Object.keys(args),
  fs.readFileSync(path.join(input.reference, file), 'utf8')
    .replace(/^import .+$/gm, '')
    .replace('export default ' + key, '')
    + '\nreturn ' + key
)(...Object.values(args))
const CustomAlias = await load('models/alias/CustomAlias.js', 'CustomAlias',
  { fs: fixtureFs, lodash, Meta, miaoPath: root })
let handlers
const app = { reg(value) { handlers = Object.values(value) } }
await load('apps/alias.js', 'app', { App: { init: () => app }, Meta, CustomAlias })
const outputs = []
for (const cmd of input.cases) {
  const replies = []
  const handler = handlers.find(entry => entry.rule.test(cmd))
  await handler?.fn({ msg: cmd, reply: async value => { replies.push(value) } })
  outputs.push(replies)
}
process.stdout.write(JSON.stringify(outputs))
"""
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            input=json.dumps(
                {
                    "project": str(project),
                    "root": str(self.root / "reference"),
                    "reference": str(reference),
                    "cases": cases,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        actual = []
        for case in cases:
            suffix = re.sub(r"^[#*](?:星铁)?喵喵别名", "", case)
            result = self.command(suffix)
            actual.append(
                [line async for line in result]
                if hasattr(result, "__aiter__")
                else [result]
            )
        self.assertEqual(actual, json.loads(completed.stdout))
