"""Reuse the fixed Miao command parser independently of the image workers."""

import asyncio
import json

from .media import ROOT


class ChangeWorker:
    def __init__(self, *, timeout: float = 5) -> None:
        self.lock = asyncio.Lock()
        self.process: asyncio.subprocess.Process | None = None
        self.closed = False
        self.timeout = timeout

    async def _stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()

    async def close(self) -> None:
        self.closed = True
        async with self.lock:
            await self._stop()

    async def _request(self, payload: bytes) -> dict | None:
        if self.process is None or self.process.returncode is not None:
            self.process = await asyncio.create_subprocess_exec(
                "node",
                str(ROOT / "engine" / "change-worker.mjs"),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        process = self.process
        process.stdin.write(payload)
        await process.stdin.drain()
        line = await process.stdout.readline()
        if not line:
            raise EOFError
        response = json.loads(line)
        if "result" not in response:
            raise ValueError("面板换装规则无法解析此指令")
        return response["result"]

    async def parse(self, text: str, aliases: dict) -> dict | None:
        if self.closed:
            raise RuntimeError("换装判定进程已关闭")
        deadline = asyncio.get_running_loop().time() + self.timeout
        payload = (
            json.dumps({"text": text, "aliases": aliases}, ensure_ascii=False).encode()
            + b"\n"
        )
        try:
            async with asyncio.timeout_at(deadline):
                await self.lock.acquire()
        except TimeoutError:
            raise ValueError("面板换装规则暂时不可用") from None
        try:
            if self.closed:
                raise RuntimeError("换装判定进程已关闭")
            for attempt in range(2):
                try:
                    async with asyncio.timeout_at(deadline):
                        return await self._request(payload)
                except asyncio.CancelledError:
                    # Discard any late reply before admitting the next command.
                    await self._stop()
                    raise
                except (OSError, EOFError, TimeoutError, json.JSONDecodeError) as error:
                    await self._stop()
                    if attempt or isinstance(error, (FileNotFoundError, TimeoutError)):
                        raise ValueError("面板换装规则暂时不可用") from None
        finally:
            self.lock.release()
