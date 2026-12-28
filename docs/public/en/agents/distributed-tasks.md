# Agent guide: distributed tasks with Taskiq

Use this guide when the application needs durably queued work: a separate worker service, queues, schedules, retries or
broadcasts. A short coroutine inside a page request, a fixed local worker and an SSE push are different things: choose
with [the background work guide](background-work.md) first. It also has the settings, the database record, the task and
the submit and query views for the common case; this guide covers the rest.

Taskiq with NATS JetStream and Redis is built in. Do not add Celery or RabbitMQ, a second message bus or task runner, a
generic task admin, your own `TaskSettings`, or a broker looked up on `app.ctx`.

## Before writing

Check Git, the services, their installed Apps, the real YAML, database and storage. Do not change the configuration,
queues or data the user is running on in order to experiment. Ask the user for the business facts: arguments and who may
run the task, its side effects, whether a result is needed, how work splits into queues, schedule time zones, and which
NATS and Redis to use.

## Choose by need

| The task needs… | Use |
| --- | --- |
| to run once, later, in a worker | `await task.kiq(...)` |
| to be kept apart from other work by name | `@broker.task(queue_name=...)` and `taskiq.consume_queues` |
| to run periodically, fixed in code | a `schedule` label and one Scheduler service |
| to run at a time or interval chosen at run time | `schedule_source` and one Scheduler service |
| to try again after an exception | `retry_on_error=True` and the Scheduler |
| to never run twice at once, in any worker | a [Redis lock](cache-and-network.md#redis-lock) held for the run, and a look at the record inside it |
| to reach every online worker process | a broadcast |
| to return a value to a browser | a result, bound to its owner |

## Services and settings that must match

```python
# services/task_worker.py
from oldman.runtime import TaskiqWorkerApplication


class TaskWorkerService(TaskiqWorkerApplication):
    """Processes, connections and shutdown belong to the framework."""
```

```python
# services/task_scheduler.py
from oldman.runtime import TaskiqSchedulerApplication


class TaskSchedulerService(TaskiqSchedulerApplication):
    """Publishes due schedules; it does not execute tasks."""
```

- Reuse an existing Taskiq service, or create one with `startservice` (type `taskiq_worker` or `taskiq_scheduler`). The
  file name gives the command and the YAML name. Run `settings init` for a new service, `settings sync` / `check` for an
  existing one. Do not make `run.sh` or the web service start the others.
- Web, Worker and Scheduler need the same `taskiq.namespace`, the same NATS server and, for results and schedules, the
  same Redis address and database number (`taskiq.nats_alias`, `taskiq.redis_alias`). Worker and Scheduler list in
  `apps` only the Apps whose models and tasks they need, with the matching database and User model. Storage a task writes
  to must be reachable by whoever reads it; local media is not synchronized between machines.
- A loopback NATS or Redis URL without authentication is a development setting, not a production one.
- Workers and the Scheduler load the `tasks` module of their installed Apps by themselves (`AppConfig.tasks_module`
  defaults to `tasks`; do not repeat it). A web service, simple service or App command imports the task it publishes.
  Task modules declare no database tables.
- Run one Scheduler per namespace. Adding Workers does not add Schedulers.

Publishing: web services, simple services and App commands already start and close the broker; never call
`startup`/`shutdown` per request. Only a shell or script enters `async with broker` on its own loop, and never inside a
running web lifecycle. `from oldman.tasks.distributed import broker` needs a bootstrapped service with
`taskiq.enabled: true`, so a view that must also work with Taskiq off checks the setting before importing the tasks.

## Declare and publish

```python
# apps/reports/tasks.py
from oldman.tasks.distributed import broker


@broker.task(queue_name="reports")
async def build_report(report_id: int) -> dict[str, int]:
    """Load the data by id inside the task and return plain values."""
    return {"report_id": report_id}
```

```python
# in an async view, after its permission and input checks
job = await build_report.kiq(report_id)
# or with your own task id and per-message labels
await build_report.kicker().with_task_id(task_id).with_labels(ignore_result=True).kiq(report_id)
```

- Pass plain serializable values and record ids, never a request, database session, ORM object or connection. Use
  `db_manager`, storage and HTTP clients inside the task with their own contexts and cleanup.
- `.kiq()` waits for the queue to confirm the message, not for the function. Do not hold an HTTP request open for a slow
  result.
- Without `queue_name` a task goes to `default`. A worker consumes only `taskiq.consume_queues` (default `["default"]`),
  so list every queue you use. Queue and namespace names are letters, digits, `_` and `-`.
- One ordinary message is executed by one worker process listening on its queue.

## Limits that are easy to get wrong

- Concurrency is `workers` × `max_async_tasks`, shared by all queues. Two processes with three concurrent tasks each and
  two queues give six in total, not six per queue.
- `max_prefetch` is extra admission in a process, `max_ack_pending` caps unacknowledged messages of one queue across all
  processes, `stream_max_bytes` caps stored tasks (when full, publishing fails). None of them is another of these. See
  [configuration and defaults](../developers/distributed-tasks.md#configuration-and-defaults).
- Awaiting a decorated function directly is a plain call inside the current task; only `.kiq()` queues. A parent that
  holds a slot while waiting for a queued child in the same pool can deadlock once all slots are parents: do not wait in
  the parent, or give the children another worker service.
- A coroutine you start with `create_task` inside a task is not durable and not counted by Taskiq. Await it and clean up.
- Do not call `time.sleep` or blocking computation in a task: it can stop acknowledgment renewal and cause redelivery.
  A long task is not redelivered merely for being long.
- Namespace and queue names are not permissions. Only trusted processes may write to NATS and Redis. A browser gets a
  fixed set of operations; it never chooses a task name, arbitrary arguments or a schedule.

## Results and who may read them

Results live in Redis for `result_ex_time` seconds (default 24 hours) from the write; reading does not renew them.

```python
from taskiq_redis.exceptions import ResultIsMissingError

from oldman.tasks.distributed import broker

# only after you have checked that task_id belongs to the signed-in user
try:
    result = await broker.result_backend.get_result(task_id)
except ResultIsMissingError:
    result = None  # unknown: not the same as "still running"
```

- Record `(user, task_id)` in the application before publishing (a failed publish may still have delivered), and refuse
  any id the user does not own. Never expose a lookup of arbitrary ids.
- Read once and catch the error. Do not call `is_ready` first: the result can expire between the two commands. Let real
  connection and decoding errors propagate.
- Then check `result.is_err` and use `return_value` or `error`.
- Missing can mean unfinished, expired, ignored, failed to save or wrong namespace. Never republish because of it.
- Saving the result can fail and the message still be acknowledged. Decide business success from your own record, and
  never redo work because Redis has no result. No result is stored with `ignore_result=True` or for broadcasts.
- Do not build a task history table for a simple case that does not need one.

## Schedules

A fixed schedule is a label on the task, read when the Scheduler starts (restart it after changing it):

```python
@broker.task(queue_name="reports", ignore_result=True, schedule=[{"cron": "0 3 * * *"}])
async def nightly_cleanup() -> None:
    """Cron is UTC unless the entry sets cron_offset."""
```

A dynamic one is created by an explicit business action, never on a GET or at each web worker's start:

```python
import datetime as dt

from oldman.tasks.distributed import schedule_source

when = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=10)
await build_report.kicker().with_schedule_id(schedule_id).schedule_by_time(schedule_source, when, report_id)
# also schedule_by_interval(schedule_source, seconds, ...) and schedule_by_cron(schedule_source, "*/2 * * * *", ...)
await schedule_source.delete_schedule(schedule_id)
```

- Use the framework's `schedule_source`; do not create a `RedisScheduleSource`. Offer users a way to cancel, after
  checking the schedule is theirs.
- Cancel does not withdraw a task already queued, or one the Scheduler has cached and is about to send.
- Times are not exact (the source refreshes every `schedule_update_interval`, 5 s by default), missed intervals are not
  all replayed, and a first interval run may happen at once after a start.
- Nothing runs on schedule while the Scheduler is stopped. Dynamic schedules survive only as well as Redis persists them.

## Retries and repeated execution

```python
@broker.task(queue_name="reports", retry_on_error=True, max_retries=3, delay=5)
async def sync_remote(record_id: int) -> None:
    """At most three runs in total, five seconds apart, sent by the Scheduler."""
```

An ordinary exception is not retried unless the task asks for it, and retries need a running Scheduler. Intermediate
failures store no result.

A task can still run more than once, so make its writes idempotent with what fits the effect (a unique constraint, a
conditional `UPDATE`, an external idempotency key), not a new deduplication table per task. Causes:

- the worker crashed, or its acknowledgment was lost, after the business write;
- a caller published again with a new id, or resent outside the `duplicate_window` (120 s) that deduplicates by id;
- an explicit retry;
- a one-time schedule was sent but could not be deleted and is sent again.

Do not promise that a task never repeats, and do not automatically republish one whose outcome is unknown
([cases in detail](../users/distributed-tasks.md#6-under-what-circumstances-may-it-be-repeated-and-how-to-deal-with-it)).

## Broadcasts

```python
await refresh_cache.kicker().with_labels(broadcast=True).kiq()
```

Each execution process that is online and listening on the task's queue gets a copy. Results are ignored and there are
no retries; offline or slow consumers lose the message. It is not an RPC that reaches all servers and collects answers.

## Start, stop and remote calls

- A startup that uses up `startup_attempts` fails. A running worker replaces crashed processes without that limit.
- `./run.sh <service> stop` waits and then force-stops the whole group at `stop_timeout`; do not add a kill command,
  a monitor process or a copy of the framework's process manager, receiver or scheduler loop.
- To ask another service from inside a task, use `oldman.providers.nats.bus` as the demo's `project_rpc` does. With
  `nats_bus.enabled` the worker processes and the Scheduler open and close it themselves: no `async with bus` in a task.
  They only send and never load `events`, even with `consume: true`; receive in a `SimpleApplication`. A queued task does
  not make the remote call immune to timeouts
  ([communication tutorial](../users/service-communication.md#5-call-rpc-from-taskiq-task)).
- Do not move RPC, Redis SSE, notification storage or fixed local workers into Taskiq.

## Demo files

The demo is a separate repository, <https://github.com/alexliyu7352/oldman-epg-dashboard>; run it with the
[user tutorial](../users/distributed-tasks.md).

- `services/task_worker.py`, `services/task_scheduler.py`; `data/task_worker_settings.example.yaml` and
  `data/task_scheduler_settings.example.yaml` (matching namespace, two queues).
- `apps/examples/tasks.py`: database summary, storage export, retry, conditional `UPDATE`, broadcast, `project_rpc`.
- `apps/examples/views/tasks.py` and `templates/pages/examples/tasks/`: login and CSRF, fixed operations, ownership,
  ordinary forms and response actions. Its `_result` is the demo's own helper, not a framework API.
- `tests/test_examples_tasks.py`: task functions on real SQLite and storage; not a substitute for a real worker.

## Verify

Run the services with real NATS and Redis (never an in-memory broker) on ports, namespace and storage of your own, and
note their PIDs. Check what this change touches:

1. A real task is published; the worker's log, database writes or files show it ran. A business exception really happens
   in the worker.
2. With the worker stopped the task queues; after start the same id completes. For schedules and retries run the
   Scheduler and see the firing, the cancellation and the retry, not only an entry in Redis.
3. Results, `ignore_result` and expiry behave as configured; a second user cannot read the first user's result.
4. For pages, click through them in a real browser from the sidebar, leave and return, and check loading state and the
   error message when a service is unreachable. Report those two separately.
5. Stop with the project's commands and check processes are gone. A kill in test cleanup is not a graceful exit. Never
   stop services you did not start.
6. Do not commit real YAML, databases, result files or credentials. Say what was not covered (clusters, load). If a page
   shows a Form or HTTP bug unrelated to tasks, find its cause and ask; no Taskiq-specific patch to get a pass.
