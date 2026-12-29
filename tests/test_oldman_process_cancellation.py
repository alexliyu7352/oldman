"""Check actual spawned children and result-reader shutdown, not mocked handles."""

import asyncio
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path

from oldman.processes import AsyncProcessManager, ProcessInterruptedError, ProcessTimeoutError


def slow_target(marker: str) -> None:
    """Signal that the target has started before the parent cancels it."""
    Path(marker).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(30)


def stopped_target() -> None:
    """End as a stop signal to the whole process group ends it."""
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(30)


def leaving_target() -> None:
    """Leave without returning."""
    os._exit(3)


def none_target() -> None:
    """Finish with None as its result."""


def large_target() -> dict:
    """Exceed the pipe buffer so concurrent Queue draining is exercised."""
    return {"payload": b"x" * (2**20)}


class ProcessCancellationTests(unittest.IsolatedAsyncioTestCase):
    """A cancellation is prompt and remains cancellation, followed by normal reuse."""

    async def test_running_child_cancel_timeout_and_large_result(self) -> None:
        manager = AsyncProcessManager(workers=1)
        with tempfile.TemporaryDirectory(prefix="oldman-process-test-", dir="/tmp") as temporary:
            marker = Path(temporary) / "pid"
            try:
                task = asyncio.create_task(manager.run_with_timeout(slow_target, (str(marker),), _timeout=30))
                async with asyncio.timeout(5):
                    while not marker.exists() or not marker.read_text():
                        await asyncio.sleep(0.02)
                pid = int(marker.read_text())
                started = time.monotonic()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertLess(time.monotonic() - started, 2)
                self.assertFalse(Path(f"/proc/{pid}").exists())
                self.assertEqual(manager.active_processes, set())
                result = await manager.run_with_timeout(large_target, _timeout=5)
                assert result is not None
                self.assertEqual(result["payload"], b"x" * (2**20))
                with self.assertRaises(ProcessTimeoutError):
                    await manager.run_with_timeout(slow_target, (str(marker),), _timeout=1)
                self.assertFalse(Path(f"/proc/{int(marker.read_text())}").exists())
            finally:
                await manager.shutdown()
            started = time.monotonic()
            await asyncio.get_running_loop().shutdown_default_executor()
            self.assertLess(time.monotonic() - started, 2, "Queue reader survived operation cleanup")

    async def test_work_that_did_not_finish_is_not_a_result_of_none(self) -> None:
        manager = AsyncProcessManager(workers=1)
        try:
            self.assertIsNone(await manager.run_with_timeout(none_target, _timeout=20))
            for target, code in ((stopped_target, -signal.SIGTERM), (leaving_target, 3)):
                with self.subTest(target=target.__name__), self.assertRaisesRegex(ProcessInterruptedError, f"exit code {int(code)} "):
                    await manager.run_with_timeout(target, _timeout=20)
        finally:
            await manager.shutdown()

    async def test_the_shutdown_of_the_manager_interrupts_the_work_and_cancels_nobody(self) -> None:
        manager = AsyncProcessManager(workers=1)
        with tempfile.TemporaryDirectory(prefix="oldman-process-test-", dir="/tmp") as temporary:
            marker = Path(temporary) / "pid"
            running = asyncio.create_task(manager.run_with_timeout(slow_target, (str(marker),), _timeout=30))
            async with asyncio.timeout(20):
                while not marker.exists() or not marker.read_text():
                    await asyncio.sleep(0.02)
            waiting = asyncio.create_task(manager.run_with_timeout(none_target))
            # shutdown() cancels the task that watches the process; done here first, whichever of the two is quicker.
            ((_process, monitor),) = manager.active_processes
            monitor.cancel()
            await manager.shutdown()
            for task in (running, waiting):
                with self.assertRaises(ProcessInterruptedError):
                    await task
            with self.assertRaises(ProcessInterruptedError):
                await manager.run_with_timeout(none_target)
