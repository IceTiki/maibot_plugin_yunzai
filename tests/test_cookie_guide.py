"""Verify fixed genshin defaults and per-bot migration of Cookie guide addresses."""

import tempfile
import unittest
from pathlib import Path

import yaml

from yunzai.legacy import cookie_guide, import_settings
from yunzai.store import Store


class CookieGuideTests(unittest.TestCase):
    default_url = "https://docs.qq.com/doc/DUWNVQVFTU3liTVlO"

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / "test.sqlite")
        self.user_path = self.root / "plugins/genshin/config/mys.set.yaml"
        self.default_path = self.root / "plugins/genshin/defSet/mys/set.yaml"

    def write(self, path: Path, data: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")

    def test_clean_install_uses_fixed_default(self) -> None:
        self.assertEqual(cookie_guide(self.store, "bot-a"), self.default_url)
        self.assertEqual(
            import_settings(self.store, "bot-a", self.root)["Cookie教程新增"], 0
        )
        self.assertEqual(cookie_guide(self.store, "bot-a"), self.default_url)

    def test_config_precedes_snapshot_default_and_retries_do_not_replace_it(
        self,
    ) -> None:
        custom = "http://docs.example.org/cookie?locale=zh-CN#binding"
        self.write(self.default_path, {"cookieDoc": "https://docs.example.org/default"})
        self.write(self.user_path, {"cookieDoc": custom})
        self.assertEqual(
            import_settings(self.store, "bot-a", self.root)["Cookie教程新增"], 1
        )
        self.assertEqual(cookie_guide(self.store, "bot-a"), custom)
        self.assertEqual(cookie_guide(self.store, "bot-b"), self.default_url)
        revised = "https://docs.example.org/revised"
        self.write(self.user_path, {"cookieDoc": revised})
        self.assertEqual(
            import_settings(self.store, "bot-a", self.root)["Cookie教程新增"], 0
        )
        self.assertEqual(
            import_settings(self.store, "bot-b", self.root)["Cookie教程新增"], 1
        )
        self.assertEqual(cookie_guide(self.store, "bot-a"), custom)
        self.assertEqual(cookie_guide(self.store, "bot-b"), revised)

    def test_invalid_or_empty_config_falls_back_without_storing_it(self) -> None:
        fallback = "https://docs.example.org/default"
        self.write(self.default_path, {"cookieDoc": fallback})
        invalid = (
            None,
            [],
            "javascript:alert(1)",
            "https://",
            "https://-invalid.example.org/",
            "https://example.org:99999/",
            "https://user:password@example.org/",
            "https://example.org/a\nextra text",
            "https://[::1]extra/",
        )
        for index, value in enumerate(invalid):
            with self.subTest(value=value):
                self.write(self.user_path, {"cookieDoc": value})
                account = f"bot-{index}"
                self.assertEqual(
                    import_settings(self.store, account, self.root)["Cookie教程新增"], 1
                )
                self.assertEqual(cookie_guide(self.store, account), fallback)
        self.default_path.unlink()
        self.user_path.write_text("cookieDoc: [", encoding="utf-8")
        self.assertEqual(
            import_settings(self.store, "malformed-yaml", self.root)["Cookie教程新增"],
            0,
        )
        self.assertEqual(cookie_guide(self.store, "malformed-yaml"), self.default_url)
