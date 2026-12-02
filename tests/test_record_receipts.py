"""Offline tests for imported pool counts and QQ attachment receipts."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from migrate import migrate
from yunzai.store import Store
from yunzai.transport import ADAPTER, Target, attachment, send_export


class ImportReportTests(unittest.TestCase):
    def test_native_qq_import_requires_original_ids_and_required_fields(self) -> None:
        target = Target("qq", "90001", "90002", "", "", "private")
        uid = "600000001"
        row = {
            "id": "1000001",
            "name": "合成角色",
            "item_type": "角色",
            "rank_type": "5",
            "time": "2025-01-01 00:00:00",
        }

        def native(pools: dict) -> bytes:
            return json.dumps({"uid": uid, "gachaLog": pools}).encode()

        no_id = {key: value for key, value in row.items() if key != "id"}
        missing_name = {key: value for key, value in row.items() if key != "name"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "records.sqlite")
            for pools in (
                {"301": [no_id]},
                {"301": [missing_name]},
                {"301": [{**row, "id": 1000001}]},
                {"301": [{**row, "uid": "600000002"}]},
                {"invalid": [row]},
                {"301": {}},
            ):
                with self.subTest(pools=pools), self.assertRaisesRegex(
                    ValueError, "^抽卡记录格式异常，请检查卡池、UID 和记录 ID$"
                ):
                    store.import_record_report(target.owner, native(pools))
            for pools in ({}, {"301": []}):
                with self.assertRaisesRegex(ValueError, "^文件中没有抽卡记录$"):
                    store.import_record_report(target.owner, native(pools))
            self.assertEqual(store.records(target.owner, "gs", uid), [])
            self.assertEqual(
                store.import_record_report(target.owner, native({"301": [row]})),
                {"gs": {"301": 1}},
            )
            self.assertEqual(
                store.import_record_file("other", native({"301": [no_id]}))["gs"][0],
                1,
            )
            snapshot = root / "snapshot"
            pool_file = snapshot / "gachaJson" / target.user / uid / "301.json"
            pool_file.parent.mkdir(parents=True)
            pool_file.write_text(json.dumps([no_id]), encoding="utf-8")
            self.assertEqual(migrate(snapshot, target.account, store)["抽卡新增"], 1)
            self.assertEqual(len(store.records(target.owner, "gs", uid)), 2)

    def test_report_counts_reads_without_changing_legacy_insert_counts(self) -> None:
        def account(uid: str, pool: str) -> dict:
            return {
                "uid": uid,
                "list": [
                    {
                        "id": "1000001",
                        "item_id": "1001",
                        "gacha_type": pool,
                        "time": "2025-01-01 00:00:00",
                    }
                ],
            }

        payload = {
            "hk4e": [account("600000001", "301")],
            "hkrpg": [account("800000001", "11")],
        }
        raw = json.dumps(payload).encode()
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "records.sqlite")
            with patch.object(store, "connection", wraps=store.connection) as connection:
                report = store.import_record_report("fixture", raw)
                connection.assert_called_once_with(True)
            self.assertEqual(report, {"gs": {"301": 1}, "sr": {"11": 1}})
            self.assertEqual(store.import_record_report("fixture", raw, "sr"), {"sr": {"11": 1}})
            count, inserted = store.import_record_file("fixture", raw)["gs"]
            self.assertEqual((count, inserted["301"]), (1, 0))
            self.assertEqual(len(store.records("fixture", "gs", "600000001")), 1)

    def test_bad_json_remains_distinct_from_unsupported_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "records.sqlite")
            for raw, error in ((b"{", json.JSONDecodeError), (b"\xff", UnicodeDecodeError)):
                with self.assertRaises(error):
                    store.import_record_report("fixture", raw)
            for raw in (b"{}", b"[]"):
                with self.assertRaisesRegex(ValueError, "非统一祈愿记录标准"):
                    store.import_record_report("fixture", raw, "gs")
            with self.assertRaisesRegex(ValueError, "需要 JSON 对象"):
                store.import_record_file("fixture", b"[]")


class AttachmentReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_json_name_and_embedded_url_fallback(self) -> None:
        target = Target("qq", "10", "20", "", "", "")
        url = "https://offline.invalid/signed"
        file = {"name": "record.txt", "url": url}
        for file_id in (None, "fixture-id"):
            with self.subTest(file_id=file_id):
                call = AsyncMock(side_effect=[{"retcode": 1}, {"data": {}}])
                ctx = SimpleNamespace(api=SimpleNamespace(call=call))
                with patch("yunzai.transport.read_file_link", return_value=b'{}') as read:
                    result = await attachment(ctx, {**file, "file_id": file_id}, "", "", target)
                self.assertEqual(result, b'{}')
                read.assert_called_once_with(url)
                self.assertEqual(call.await_count, 2 if file_id else 0)

    async def test_attachment_too_large_never_retries_with_its_url(self) -> None:
        target = Target("qq", "10", "20", "", "", "")
        file = {"name": "record", "file_id": "fixture", "url": "https://offline.invalid"}
        call = AsyncMock(return_value={"data": {"base64": "a" * 12}})
        ctx = SimpleNamespace(api=SimpleNamespace(call=call))
        with (
            patch("yunzai.transport.LIMIT", 3),
            patch("yunzai.transport.read_file_link") as read,
        ):
            with self.assertRaisesRegex(ValueError, "^附件过大$"):
                await attachment(ctx, {**file, "size": 4}, "", "", target)
            call.assert_not_awaited()
            with self.assertRaisesRegex(ValueError, "^附件过大$"):
                await attachment(ctx, file, "", "", target)
        call.assert_awaited_once()
        read.assert_not_called()

    async def test_link_and_download_failures_are_distinct(self) -> None:
        target = Target("qq", "10", "20", "30", "", "")
        file = {"name": "fixture.json", "file_id": "float", "busid": "102"}
        rejected = {"retcode": 1}
        for link in ({"retcode": 0, "data": {}}, OSError()):
            call = AsyncMock(side_effect=[rejected, link])
            with self.assertRaisesRegex(ValueError, "^文件链接获取失败$"):
                await attachment(SimpleNamespace(api=SimpleNamespace(call=call)), file, "", "", target)
            self.assertEqual(call.await_args.args, (ADAPTER + "get_group_file_url",))
            self.assertEqual(call.await_args.kwargs["params"], {"file_id": "float", "group_id": 30, "busid": 102})

        link = {"retcode": 0, "data": {"url": "https://offline.invalid/fixture.json"}}
        call = AsyncMock(side_effect=[rejected, link])
        file["url"] = "https://alternative.invalid/fixture.json"
        with (
            patch("yunzai.transport.download_qq_file", side_effect=OSError()) as download,
            patch("yunzai.transport.read_file_link") as read,
        ):
            with self.assertRaisesRegex(ValueError, "^下载json文件错误$"):
                await attachment(SimpleNamespace(api=SimpleNamespace(call=call)), file, "", "", target)
        download.assert_called_once_with(link["data"]["url"])
        read.assert_not_called()

    async def test_export_uses_uid_filename_and_user_facing_failure(self) -> None:
        target = Target("qq", "10", "20", "", "", "")
        call = AsyncMock(side_effect=[{"retcode": 0}, {"retcode": 1}])
        ctx = SimpleNamespace(api=SimpleNamespace(call=call))
        await send_export(ctx, target, "600000001", {"list": []})
        self.assertEqual(call.await_args.args, (ADAPTER + "upload_private_file",))
        self.assertEqual(call.await_args.kwargs["params"]["name"], "600000001.json")
        with self.assertRaisesRegex(ValueError, "^导出失败"):
            await send_export(ctx, target, "600000001", {"list": []})
