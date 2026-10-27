"""Restart a Web worker whose event loop stopped answering (``web.worker_health``).

Every worker sends a heartbeat through a queue the main process shares; a monitor process the worker manager
runs restarts a worker that misses ``max_misses`` heartbeats in a row. The workers' own liveness (a process that
exited) is the manager's job already; this catches a worker that is alive but stuck, such as a loop blocked by
synchronous work.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from multiprocessing import Manager
from queue import Empty, Full
from signal import SIGINT, SIGTERM, signal
from typing import Any

from sanic.application.constants import ServerStage
from sanic.exceptions import SanicException

from oldman.conf.schemas import WorkerHealthConfig
from oldman.logging import get_logger
from oldman.web.routing import WebApp

logger = get_logger("default.runtime.worker_health")


class _Stale(ValueError):
    """A worker missed as many heartbeats in a row as the settings allow."""


@dataclass
class _WorkerState:
    name: str
    last: datetime
    misses: int = 0

    def report(self, timestamp: float) -> None:
        if self.misses:
            logger.info("Worker %s answers again", self.name)
        self.last = datetime.fromtimestamp(timestamp)
        self.misses = 0

    def check(self, missed_threshold: int, max_misses: int) -> None:
        """Count one miss each time `missed_threshold` more seconds pass without a heartbeat."""
        if self.last < datetime.now() - timedelta(seconds=missed_threshold * (self.misses + 1)):
            self.misses += 1
            logger.warning("Worker %s missed a heartbeat (%d/%d)", self.name, self.misses, max_misses)
            if self.misses >= max_misses:
                raise _Stale

    def reset(self) -> None:
        self.misses = 0
        self.last = datetime.now()


@dataclass
class WorkerHealthMonitor:
    """The monitor process: reads heartbeats and asks the manager to restart a worker that went quiet."""

    monitor_publisher: Any
    missed_threshold: int
    max_misses: int
    run: bool = field(default=True, init=False)

    def __call__(self, process_names: list[str], health_queue: Any) -> None:
        signal(SIGINT, self.stop)
        signal(SIGTERM, self.stop)
        now = datetime.now()
        states = {name: _WorkerState(name=name, last=now) for name in process_names}
        while self.run:
            try:
                name, timestamp = health_queue.get(timeout=0.05)
            except Empty:
                pass
            else:
                if name in states:
                    states[name].report(timestamp)
            for state in states.values():
                try:
                    state.check(self.missed_threshold, self.max_misses)
                except _Stale:
                    logger.warning("Restarting worker %s: it stopped sending heartbeats", state.name)
                    state.reset()
                    self.monitor_publisher.send(state.name)

    def stop(self, *_: Any) -> None:
        self.run = False


def install_worker_health(app: WebApp, config: WorkerHealthConfig) -> None:
    """Watch `app`'s workers as `config` says; with `enabled` off this installs nothing.

    只在有 worker manager 时生效：主进程在 `main_process_start` 建共享队列，`main_process_ready` 把监视进程交给
    manager，每个 worker 在 `after_server_start` 起一个心跳任务。没有 manager（单进程运行）时记一条 INFO 后不做。
    """
    if not config.enabled:
        return

    async def share_queue(app: WebApp) -> None:
        app.shared_ctx.health_queue = Manager().Queue(maxsize=max(app.state.workers, 1) * 2)

    async def start_monitor(app: WebApp) -> None:
        try:
            manager = app.manager
        except SanicException:
            logger.info("Worker health checks are off: %s runs without a worker manager", app.name)
            return
        monitor = WorkerHealthMonitor(manager.monitor_publisher, config.missed_threshold, config.max_misses)
        process_names = [process.name for process in manager.transient_processes]
        manager.manage("HealthMonitor", monitor, {"process_names": process_names, "health_queue": app.shared_ctx.health_queue})

    async def send_heartbeats(app: WebApp) -> None:
        multiplexer = getattr(app, "multiplexer", None)
        queue = getattr(app.shared_ctx, "health_queue", None)
        if multiplexer is None or queue is None:
            return
        app.add_task(_heartbeats(app, multiplexer.name, queue, config.report_interval), name="worker_health")

    app.main_process_start(share_queue)
    app.main_process_ready(start_monitor)
    app.after_server_start(send_heartbeats)


async def _heartbeats(app: WebApp, name: str, queue: Any, interval: int) -> None:
    """Put `(name, now)` on the queue every `interval` seconds while the worker serves."""
    sent = datetime.now()
    while app.state.stage is ServerStage.SERVING:
        now = datetime.now()
        if sent < now - timedelta(seconds=interval):
            try:
                queue.put_nowait((name, now.timestamp()))
            except Full:
                pass
            sent = now
        await asyncio.sleep(0.1)


__all__ = ["WorkerHealthMonitor", "install_worker_health"]
