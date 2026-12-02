"""Exercise framing and lifecycle against the bundled Node parser."""

import asyncio
import shutil
import unittest
from unittest.mock import patch

from yunzai.change_worker import ChangeWorker
from yunzai.media import ROOT


@unittest.skipUnless(
    shutil.which("node") and (ROOT / "engine/runtime/REVISION").is_file(),
    "The bundled Node parser is required",
)
class ChangeWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.worker = ChangeWorker(timeout=8)
        self.addAsyncCleanup(self.worker.close)

    async def test_concurrent_alias_snapshots_are_isolated(self) -> None:
        async def parse(role: str) -> dict | None:
            return await self.worker.parse(
                "#实验角色面板换0命", {"gs": {"实验角色": role}, "sr": {}}
            )

        results = await asyncio.gather(
            parse("刻晴"), parse("胡桃"), parse("不认识"), parse("刻晴")
        )
        self.assertEqual(
            [str(result["char"]) if result else None for result in results],
            ["10000042", "10000046", None, "10000042"],
        )

    async def test_exited_worker_restarts(self) -> None:
        first = await self.worker.parse("#刻晴面板换0命", {})
        process = self.worker.process
        process.kill()
        await process.wait()
        second = await self.worker.parse("#胡桃面板换1命", {})
        self.assertIsNot(process, self.worker.process)
        self.assertEqual(str(first["char"]), "10000042")
        self.assertEqual(str(second["char"]), "10000046")

    async def test_cancelled_request_cannot_leave_a_reply_for_next_caller(self) -> None:
        await self.worker.parse("#刻晴面板换0命", {})
        process = self.worker.process
        waiting = asyncio.Event()
        never_release = asyncio.Event()
        readline = process.stdout.readline

        async def hold_real_reply() -> bytes:
            line = await readline()
            waiting.set()
            await never_release.wait()
            return line

        with patch.object(process.stdout, "readline", side_effect=hold_real_reply):
            request = asyncio.create_task(self.worker.parse("#胡桃面板换1命", {}))
            try:
                await asyncio.wait_for(waiting.wait(), timeout=3)
                following = asyncio.create_task(
                    self.worker.parse("#刻晴面板换2命", {})
                )
            finally:
                request.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await request
        result = await following
        self.assertIsNot(process, self.worker.process)
        self.assertIsNotNone(process.returncode)
        self.assertEqual(str(result["char"]), "10000042")
        self.assertEqual(result["change"]["char"]["cons"], 2)

    async def test_queue_deadline_does_not_stop_active_process(self) -> None:
        await self.worker.parse("#刻晴面板换0命", {})
        process = self.worker.process
        waiting, release = asyncio.Event(), asyncio.Event()
        readline = process.stdout.readline

        async def hold_real_reply() -> bytes:
            waiting.set()
            await release.wait()
            return await readline()

        with patch.object(process.stdout, "readline", side_effect=hold_real_reply):
            active = asyncio.create_task(self.worker.parse("#刻晴面板换1命", {}))
            try:
                await asyncio.wait_for(waiting.wait(), timeout=3)
                with patch.object(self.worker, "timeout", 0.05):
                    with self.assertRaisesRegex(ValueError, "暂时不可用"):
                        await asyncio.wait_for(
                            self.worker.parse("#胡桃面板换0命", {}), timeout=1
                        )
                self.assertFalse(active.done())
                self.assertIs(self.worker.process, process)
                self.assertIsNone(process.returncode)
            finally:
                release.set()
                result = await active
        self.assertEqual(result["change"]["char"]["cons"], 1)
        result = await self.worker.parse("#胡桃面板换3命", {})
        self.assertIs(self.worker.process, process)
        self.assertEqual(result["change"]["char"]["cons"], 3)

    async def test_close_reaps_process_and_cannot_be_reopened(self) -> None:
        await self.worker.parse("#刻晴面板换0命", {})
        process = self.worker.process
        await self.worker.close()
        await self.worker.close()
        self.assertIsNotNone(process.returncode)
        self.assertIsNone(self.worker.process)
        with self.assertRaisesRegex(RuntimeError, "已关闭"):
            await self.worker.parse("#刻晴面板换1命", {})

    async def test_active_request_keeps_deadline_from_before_queue(self) -> None:
        await self.worker.parse("#刻晴面板换0命", {})
        process = self.worker.process
        active_read, release_first, queued = (
            asyncio.Event(),
            asyncio.Event(),
            asyncio.Event(),
        )
        deadlines = []
        timeout_at = asyncio.timeout_at
        readline = process.stdout.readline

        async def hold_after_first_request() -> bytes:
            if not active_read.is_set():
                active_read.set()
                await release_first.wait()
                return await readline()
            await asyncio.Event().wait()
            raise AssertionError("The second read must time out")

        def record_deadline(deadline: float):
            deadlines.append(deadline)
            queued.set()
            return timeout_at(deadline)

        with patch.object(
            process.stdout, "readline", side_effect=hold_after_first_request
        ):
            active = asyncio.create_task(self.worker.parse("#刻晴面板换1命", {}))
            try:
                await asyncio.wait_for(active_read.wait(), timeout=3)
                with (
                    patch.object(asyncio, "timeout_at", side_effect=record_deadline),
                    patch.object(self.worker, "timeout", 0.2),
                ):
                    following = asyncio.create_task(
                        self.worker.parse("#胡桃面板换2命", {})
                    )
                    await asyncio.wait_for(queued.wait(), timeout=3)
                    release_first.set()
                    with self.assertRaisesRegex(ValueError, "暂时不可用"):
                        await following
            finally:
                release_first.set()
                await active
        self.assertEqual(len(deadlines), 2)
        self.assertEqual(deadlines[0], deadlines[1])
        self.assertIsNone(self.worker.process)
        self.assertIsNotNone(process.returncode)
