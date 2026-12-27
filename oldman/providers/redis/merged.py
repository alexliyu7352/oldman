"""Merge the reads many requests make at the same moment into one round trip."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

#: The most callers one MGET answers, so that a burst cannot build a single huge command.
MAX_CALLERS = 200


class MergedReads:
    """MGET for callers that each need a few keys: those that arrive while a read is under way go out together in the next.

    一个请求单独来时与直接 MGET 一样，立刻就读；同一时刻有很多请求时，一次往返替它们全部读完。答案不保留，每次都问 Redis。
    读取失败时，此刻在等的请求全部得到同一个异常，不让后面的再各等一次失败。``connect`` 返回要用的连接，每次读取前调用一次。
    """

    def __init__(self, connect: Callable[[], Awaitable[Any]]) -> None:
        self._connect = connect
        self._waiting: list[tuple[tuple[str, ...], asyncio.Future[list[Any]]]] = []
        self._reader: asyncio.Task[None] | None = None

    def mget(self, *keys: str) -> asyncio.Future[list[Any]]:
        """The values of these keys, in this order, None where a key is missing."""
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[list[Any]] = loop.create_future()
        self._waiting.append((keys, answer))
        if self._reader is None or self._reader.done():
            self._reader = loop.create_task(self._read())
        return answer

    async def _read(self) -> None:
        while self._waiting:
            callers, self._waiting = self._waiting[:MAX_CALLERS], self._waiting[MAX_CALLERS:]
            try:
                connection = await self._connect()
                values = iter(await connection.mget(*(key for keys, _ in callers for key in keys)))
            except Exception as exc:
                for _, answer in (*callers, *self._waiting):
                    if not answer.done():  # done already: its request was cancelled
                        answer.set_exception(exc)
                self._waiting = []
                return
            except asyncio.CancelledError:
                for _, answer in (*callers, *self._waiting):
                    answer.cancel()
                self._waiting = []
                raise
            for keys, answer in callers:
                found = [next(values) for _ in keys]
                if not answer.done():
                    answer.set_result(found)


__all__ = ["MergedReads"]
