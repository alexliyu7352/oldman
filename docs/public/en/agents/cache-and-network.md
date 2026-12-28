# Agent guide: caching and external connections

Use this guide when an application caches results, calls an upstream HTTP service, takes a Redis lock or subscribes
to a channel, or lets running services talk over NATS. Do not build a vague "message bus", another HTTP wrapper or an
extra connection singleton. Look up every `oldman` import in the [API index](../api/README.md).

## Choose by what the work needs

| The work… | Use |
| --- | --- |
| is a recomputable result shared by several workers | `RedisCache` — [Caching](#caching) |
| is a temporary result private to one process | `MemoryCache` — [Caching](#caching) |
| must not run twice at once (double submit, two processes) | a Redis lock — [Redis lock](#redis-lock) |
| needs native Redis commands or Pub/Sub | `redis_client.using(alias)` — [Pub/Sub](#redis-pubsub) |
| calls an external API or downloads a file | `MultiHttpClient` — [Outbound HTTP](#outbound-http) |
| is an online event or RPC between services | `bus` (NATS Core) — [NATS](#nats-between-services) |
| must be queued durably, scheduled, or has a task result | Taskiq, see [the background work guide](background-work.md) |
| pushes live output to a browser | [SSE](../developers/sse.md) |

The EPG Demo is a separate repository, <https://github.com/alexliyu7352/oldman-epg-dashboard>; the paths under
`apps/` and `services/` below are in it. Running it is described in
[Cache examples and external HTTP](../users/cache-and-http.md) and
[service communication](../users/service-communication.md); do not invent a second set of example services.

## Caching

Exact contracts: [Caching](../developers/cache.md).

```python
from oldman.cache import RedisCache

# "CACHE" is a Redis alias from the service YAML. Constructing does not connect.
report_cache = RedisCache("CACHE", namespace="shop:report-counts", serializer="json", timeout=5)


async def report_counts(refresh: bool = False) -> dict[str, int]:
    if not refresh:
        cached = await report_cache.get("counts")
        if cached is not None:  # None is a miss; 0, False and {} are hits
            return cached
    counts = await count_reports()  # your own query
    await report_cache.set("counts", counts, ttl=30)
    return counts
```

Rules:

- Decide with the user how stale the value may be, which processes share it and who owns the key. Put tenant, user or
  permission data into the key or namespace.
- An explicit `RedisCache` namespace must be nonempty and is used as written: the service namespace is not added, so
  name the project in it. `timeout` limits one operation; `ttl` is how long the data lives.
- Serialize with JSON or MessagePack. The default is Pickle: read it only from a trusted Redis.
- Cache errors propagate. If the business allows degraded operation, catch only the cache call, never the business
  query, and never turn a database failure into empty statistics.
- Invalidate or update after the transaction commits. Database and Redis do not commit atomically. Delete your own
  keys; never `clear()` a shared space or run `FLUSHDB`.
- Do not use `MemoryCache` for Session or permission invalidation across workers. `TwoLevelCache` does not invalidate
  other workers' local copies. Close a `MemoryCache` you created.
- Application shutdown closes the shared Redis connections; do not close them after each request.
- `@cache_async_response` and `@cache_response` log a warning and run the function when the cache fails, do not
  coalesce concurrent misses, and build keys that are not collision-free; see
  [their rules](../developers/cache.md#function-result-and-http-response-caching). With `cache_response`, the
  permission check goes above it so that a hit cannot skip it, `vary_by` must include everything the output depends on
  (such as the locale), and never cache CSRF tokens or personal data.
- Database rows have their own cache with automatic invalidation: [model caching](../developers/cache.md#model-caching).

Demo code: `apps/examples/cache_example.py` with `apps/examples/views/cache.py` (the pattern above, and response
caching), `apps/examples/cache_levels.py` (`./run.sh web cache-levels`), `apps/examples/cache_functions.py`
(`./run.sh web cached-stats`).

Two special cases:

- Sharing a cache with Django: use `oldman.compat.django.cache`. Both sides need the same Redis database and Django's
  default key prefix, version and codec. There `lock_timeout` is an expiry and `0` deletes the key, unlike `ttl=0` on
  a native cache. See [Django interoperability](../developers/cache.md#django-cache-interoperability) and
  `apps/examples/django_cache.py`; do not add Django as a production dependency, and never call Django's `clear()`.
- Images: [`ImageCache`](../developers/cache.md#image-caching) takes bytes you already have and a Storage you choose;
  do not write another downloader. It is not upload validation (non-image bytes are still saved as the original), and
  its capacity cleanup is not a strict limit on images or bytes. Demo: `apps/examples/image_cache.py`.

## Redis lock

Use a lock when the same operation must not run twice at once: a double-submitted form, two web workers or two
processes picking up the same record.

```python
from oldman.providers.redis import redis_client


async def submit_order(order_id: int) -> bool:
    """Return False when another request is already submitting this order."""
    connection = redis_client.using("DEFAULT")  # an alias from the service YAML
    lock = await connection.get_locker(f"submit-order:{order_id}", blocking_timeout=0, expire_timeout=60)
    if not await lock.acquire():
        return False  # tell the user it is already in progress
    try:
        await place_order(order_id)  # your code: first check it was not already placed
    finally:
        await lock.release()
    return True
```

- The object is a redis-py lock. `blocking_timeout` is how many seconds to wait for it (0 tries once);
  `expire_timeout` is the lease, after which Redis drops the lock even if you are still working. It is not renewed, so
  set it longer than the critical section. Releasing an expired lock raises redis-py's `LockError`.
- Work of unknown length, such as an export, renews the lease itself between two batches:
  `await lock.extend(60, replace_ttl=True)` gives it another 60 seconds. It raises `LockError` when the lease has already
  run out: stop there, somebody else may be working. No renewing task beside the work is needed.
- `async with lock:` also works and raises `LockError` when the lock is not acquired.
- Pass only your own name; it is stored under `<namespace>:lock:`.
- A lock prevents overlap, not repetition: a second submit after the first finished gets the lock. Check the state
  inside the lock, and keep database constraints for what must be unique.
- The other two lock methods have different ownership rules; see
  [locks](../developers/providers.md#locks-and-publishsubscribe) and do not mix them.

## Redis Pub/Sub

Get a binary connection with `await redis_client.using(alias).async_get_bin_conn()`. Messages are not durable. Redis
DB numbers do not isolate channels, so build channel names with `redis_key(...)`. Close the PubSub object and its
reader task before the provider closes. Do not publish examples on channels the business already uses, or send
notifications to real users.

## Outbound HTTP

Exact contracts: [Backend HTTP client](../developers/http-client.md).

```python
from oldman.contrib.http import MultiHttpClient

client = MultiHttpClient()  # tries again up to three times, waiting longer each time


async def fetch_status(base_url: str) -> dict:
    response = await client.get(f"{base_url}/status", timeout=5, follow_redirects=False)
    response.raise_for_status()  # 4xx and 5xx only
    if not response.is_success:
        raise RuntimeError(f"unexpected status {response.status_code}")
    return response.json()  # not awaited on a buffered response


async def main(base_url: str) -> None:
    """A short script: own the client and always close it."""
    await client.init_client()
    try:
        print(await fetch_status(base_url))
    finally:
        await client.close_client()
```

In a Web service the client is a module-level object shared by requests: `await client.init_client()` in
`before_server_start` after `super()`, and `await client.close_client()` in `after_server_stop`. The framework closes
caches, Redis and the database after that hook, and does not close clients you create. There is no
`async with MultiHttpClient()`.

- Do not assume a 4xx or 5xx raises. Check the status as the upstream contract says before parsing; a business error
  code inside HTTP 200 is yours to interpret.
- Do not write a retry loop. Network errors and every answer outside 2xx except 404 are tried again; change it per
  request with `retries`, `retry_backoff` (seconds) and `no_retry_statuses` (it replaces the default `[404]`, so repeat
  404 in it). POST is tried again too: use `retries=0` for writes unless the request is known to be idempotent.
- Network failures propagate as the backend's own exceptions; `HTTPClientError` does not cover them all. Do not
  swallow cancellation or programming errors. Use `asyncio.timeout` to bound a whole retry chain.
- URLs, proxy, TLS, credentials and cookies come from trusted configuration. Never fetch an unrestricted URL sent by
  the browser, and never share one cookie jar between users.
- Download with `async with client.stream(...)` and consume inside the block, once. To resume interrupted downloads use
  [`reconnect_stream`](../developers/http-client.md#resuming-after-interruption). Across backends, do not rely on
  `native_response` or copy cookie or decompression code.

Demo code: `apps/examples/http_example.py` (with a size-limited stream), `apps/examples/views/http.py`,
`apps/examples/settings.py` (the upstream URL as an App setting, read at run time) and `services/web.py`.

## NATS between services

Exact contracts, configuration and lifecycle: [NATS connections](../developers/providers.md#nats-connections-and-publishing).
Use Core for online requests and events only. Taskiq and SSE have their own subjects, clients and protocols, even where
NATS is underneath.

Each participating service enables it in its YAML; the `namespace` must match on both sides:

```yaml
nats:
  DEFAULT:
    nats_url: nats://127.0.0.1:4222
nats_bus:
  enabled: true
  nats_alias: DEFAULT
  namespace: shop
  consume: true      # only in a service that receives
  peer_id: monitor_a # needed to receive directed (peer) messages
```

Messages go in an ordinary module, `apps/notes/messages.py`, with no connection or ORM code:

```python
from oldman.serializers import MsgspecModel


class StatusRequest(MsgspecModel):
    note_id: int


class StatusReply(MsgspecModel):
    found: bool


class NoteChanged(MsgspecModel):
    note_id: int
```

Receivers go in an installed App's `events.py`, loaded by the framework (never import it from the sender):

```python
from apps.notes.messages import NoteChanged, StatusReply, StatusRequest
from oldman.providers.nats import bus


@bus.subscriber("note.changed", queue="note-indexers")
async def on_note_changed(event: NoteChanged) -> None:
    ...


@bus.subscriber("note.status", peer=True, queue="note-status-readers")
async def read_note_status(request: StatusRequest) -> StatusReply:
    return StatusReply(found=await note_exists(request.note_id))  # your own query
```

The sender, in an ordinary module or view of a running service:

```python
from apps.notes.messages import NoteChanged, StatusReply, StatusRequest
from oldman.providers.nats import bus


async def notify_and_ask(note_id: int) -> StatusReply:
    await bus.publish(NoteChanged(note_id=note_id), "note.changed")
    return await bus.request(
        StatusRequest(note_id=note_id), "note.status", StatusReply, peer_id="monitor_a", request_timeout=3,
    )
```

Rules:

- `bus` is one process-wide connection: do not take it from `request.app.ctx`, create it per request, call
  `async with bus` inside a running service, or add a facade or registry. A standalone script owns a `NATSConnection`.
- Only Web and Simple services receive; Taskiq workers, the scheduler and commands only send. A service whose only job
  is receiving is a `SimpleApplication`, see `services/nats_a.py`.
- `peer_id` on `publish`/`request` is the destination; a `peer_id` parameter on a handler is the source. Neither it
  nor the namespace is authorization.
- With the same `queue`, one receiver gets each message; without a queue, every online subscriber does. RPC takes one
  reply only: there is no node discovery or result aggregation.
- Keep failures real. Translate only known communication errors into readable UI. No responders, timeout, full buffer,
  closed connection and decode errors are not success, and `found=False` is a business answer, not an offline server.
  A timeout does not undo the remote work: never resend a write automatically.
- `publish` is not a database hook: publish after the transaction. `@bus.publisher(subject)` publishes a function's
  non-None result and then returns it.
- Do not add per-message configuration lookups, temporary connections, flushes or event persistence.

Demo code: `apps/examples/nats_messages.py`, `nats_example.py`, `apps/communication/events.py`,
`services/nats_a.py` and `nats_b.py`, `data/nats_a_settings.example.yaml`, `apps/examples/views/communication.py`
(sign-in and CSRF, partial failure) and `project_rpc` in `apps/examples/tasks.py` (RPC from a Taskiq task).

## Done means

1. Cache: written by one process and read by another; expiry and invalidation observed; 0 and False are hits; another
   namespace is untouched.
2. Lock: a second concurrent call is refused while the first holds it, and succeeds after release.
3. HTTP: a real local upstream showed success, 4xx/5xx, timeout, cancellation and a clean close. A mock returning a
   fixed object does not prove the network path.
4. NATS: your own server and two real receiver processes showed one copy per queue, one each for broadcast, nothing
   across namespaces, offline and timeout failures, and handler dependencies still usable during stop. Do not swallow
   cancellation or force-kill to make a stop pass.
5. Pages were clicked in a browser, not only called as functions: message, loading overlay, permissions and CSRF.
6. Only your own keys, channels, subjects and processes were cleaned up. Without a real broker or server, say what was
   not verified; a decorator being present is not a delivery test.
