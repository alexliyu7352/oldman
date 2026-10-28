"""web.worker_health: a worker that stops sending heartbeats is restarted, and nothing runs while it is off."""

from __future__ import annotations

import queue
import threading
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from oldman_server.exceptions import OldmanServerException

from oldman.conf.schemas import WorkerHealthConfig
from oldman.runtime.worker_health import WorkerHealthMonitor, _Stale, _WorkerState, install_worker_health


class ListenerRecorder:
    """The four lifecycle registrations install_worker_health uses, recorded instead of run."""

    def __init__(self) -> None:
        self.listeners: dict[str, Any] = {}
        self.shared_ctx = SimpleNamespace()
        self.state = SimpleNamespace(workers=2)
        self.name = "probe"

    def main_process_start(self, listener: Any) -> None:
        self.listeners["main_process_start"] = listener

    def main_process_ready(self, listener: Any) -> None:
        self.listeners["main_process_ready"] = listener

    def after_server_start(self, listener: Any) -> None:
        self.listeners["after_server_start"] = listener


class WorkerHealthTest(unittest.IsolatedAsyncioTestCase):
    def test_off_registers_nothing(self) -> None:
        app = ListenerRecorder()

        install_worker_health(app, WorkerHealthConfig())  # type: ignore[arg-type]

        self.assertEqual({}, app.listeners)

    async def test_without_a_worker_manager_no_monitor_starts(self) -> None:
        class SingleProcess(ListenerRecorder):
            @property
            def manager(self) -> Any:
                raise OldmanServerException("Can only access the manager from the main process")

        app = SingleProcess()
        install_worker_health(app, WorkerHealthConfig(enabled=True))  # type: ignore[arg-type]
        app.shared_ctx.health_queue = queue.Queue()

        with self.assertLogs("default.runtime.worker_health", "INFO") as logs:
            await app.listeners["main_process_ready"](app)
        # A worker with no multiplexer (a single process) sends nothing.
        await app.listeners["after_server_start"](app)

        self.assertIn("without a worker manager", logs.output[0])

    async def test_the_manager_runs_one_monitor_over_its_workers(self) -> None:
        app = ListenerRecorder()
        app.manager = Mock(transient_processes=[SimpleNamespace(name="Sanic-Server-0-0"), SimpleNamespace(name="Sanic-Server-1-0")])  # type: ignore[attr-defined]
        install_worker_health(app, WorkerHealthConfig(enabled=True, missed_threshold=4, max_misses=2))  # type: ignore[arg-type]
        app.shared_ctx.health_queue = queue.Queue()

        await app.listeners["main_process_ready"](app)

        name, monitor, kwargs = app.manager.manage.call_args.args  # type: ignore[attr-defined]
        self.assertEqual("HealthMonitor", name)
        self.assertEqual((4, 2), (monitor.missed_threshold, monitor.max_misses))
        self.assertEqual(["Sanic-Server-0-0", "Sanic-Server-1-0"], kwargs["process_names"])
        self.assertIs(app.shared_ctx.health_queue, kwargs["health_queue"])

    def test_misses_count_up_by_the_threshold_and_a_heartbeat_clears_them(self) -> None:
        state = _WorkerState(name="w", last=datetime.now() - timedelta(seconds=11))

        state.check(missed_threshold=10, max_misses=3)
        state.check(missed_threshold=10, max_misses=3)
        self.assertEqual(1, state.misses)
        state.last = datetime.now() - timedelta(seconds=21)
        state.check(missed_threshold=10, max_misses=3)
        self.assertEqual(2, state.misses)
        state.last = datetime.now() - timedelta(seconds=31)
        with self.assertRaises(_Stale):
            state.check(missed_threshold=10, max_misses=3)
        state.report(time.time())
        self.assertEqual(0, state.misses)

    def test_a_quiet_worker_is_restarted_by_name_and_a_reporting_one_is_not(self) -> None:
        publisher = Mock()
        monitor = WorkerHealthMonitor(publisher, missed_threshold=1, max_misses=1)
        heartbeats: queue.Queue = queue.Queue()
        stop = threading.Event()

        def keep_reporting() -> None:
            while not stop.is_set():
                heartbeats.put(("busy", time.time()))
                time.sleep(0.2)

        reporter = threading.Thread(target=keep_reporting)
        reporter.start()
        watcher = threading.Thread(target=monitor, args=(["busy", "quiet"], heartbeats))
        # The monitor installs signal handlers, which only the main thread may do.
        monitor_signal = Mock()
        with patch("oldman.runtime.worker_health.signal", monitor_signal):
            watcher.start()
            deadline = time.monotonic() + 5
            while not publisher.send.called and time.monotonic() < deadline:
                time.sleep(0.05)
            monitor.stop()
            watcher.join(2)
        stop.set()
        reporter.join(2)

        publisher.send.assert_called_once_with("quiet")


if __name__ == "__main__":
    unittest.main()
