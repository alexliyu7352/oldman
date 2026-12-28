"""Background work inside one service: one-time and periodic coroutines, and pools of long-lived worker processes.

@author:alex
@date:2025/9/1
@time:02:25
"""

__author__ = "alex"

from oldman.tasks.base import BaseTask, TaskStatus, TaskType
from oldman.tasks.manager import BaseManager, WorkerInfo
from oldman.tasks.simple import BackgroundTaskManager, TaskInfo
from oldman.tasks.worker import BaseWorker

__all__ = [
    "BackgroundTaskManager",
    "BaseManager",
    "BaseTask",
    "BaseWorker",
    "TaskInfo",
    "TaskStatus",
    "TaskType",
    "WorkerInfo",
]
