# Agent guide: pages that update in real time

Use this guide when a page must change without reloading, or a user must be told something while online. Do not build a
generic row cache, a table message bus or your own notification subscription for one live table.

## Choose by what has to reach the browser

| The need | Use |
| --- | --- |
| a status on a dashboard page that may be a few seconds old, such as a job's | no push: [a region that asks again](../developers/frontend.md#http-actions-and-navigation) |
| data the current page reads or computes itself | the request's own SSE stream, `stream.send()` |
| data produced by another request or process | `SSEPublisher`, Redis, `stream.subscribe()` |
| a message to one user, kept and marked read | `notifications.create()` |
| a message to one user, only if online now | `notifications.push()` |

High-frequency metrics are not notifications: do not store them as unread ones. Pub/Sub does not replay what was missed
while offline; on reconnect read the current state again. A periodic full snapshot, a reload on reconnect and a stored
notification are different answers; do not put every missed message in the notification table.

## The current page's own stream

```python
import asyncio

from oldman.serializers import MsgspecModel
from oldman.web import router
from oldman.web.auth import login_required
from oldman.web.sse import SSEQueueMode, SSEStream, sse
from oldman_server import Request


class Load(MsgspecModel, kw_only=True):
    cpu_percent: float


@router.get("/servers/load/events", name="server_load_events")
@login_required()
@sse.streaming(queue_mode=SSEQueueMode.LATEST, session_guard=True)
async def server_load_events(request: Request, stream: SSEStream) -> None:
    """Send the current load once a second while the page is open."""
    while not stream.is_closed:
        await stream.send(Load(cpu_percent=await read_load()), event="servers.load")  # read_load: yours
        await asyncio.sleep(1)
```

- A web service already provides `sse`; do not create an extension per request. `stream.send()` does not use Redis and
  does not need `web.sse.enabled`, but `session_guard=True` still needs the Session's Redis.
- Payloads are `MsgspecModel` subclasses of your own. Do not import a route module into a background process to get one.
- Do not hold a database session inside the send loop, and do not write records just because someone opened the page.
- `LATEST` keeps one unsent message per connection, not one per row or event: send complete snapshots, or use the
  default FIFO (a slow client is disconnected when its queue fills).
- With `session_guard=True` an ended session closes the stream and tells the browser where to sign in (`login_url=`,
  default `web.account.login_url`). Check resource access before streaming; unauthorized users must get nothing.
- Put resources in `try`/`finally`, do not swallow `CancelledError`, and do not also write through `request.respond()`.

## The browser side

```typescript
  override async mount(): Promise<void> {
    const url = this.root.dataset.omRealtimeUrl;
    if (!url) throw new Error("Realtime Table requires data-om-realtime-url");

    const client = new EventStreamClient(url);
    client.on<unknown>("examples.table.metrics", (payload) => this.apply(payload));
    this.cleanup(() => client.close());
  }
```

This is the `mount` of a component: `Component` from `oldman-web/core`, `EventStreamClient` from `oldman-web/sse`.

- Register the component in the page's own loader, and close the client in `this.cleanup`, so leaving the page closes
  the connection and returning creates one. No global permanent subscription.
- The template is ordinary HTML: the component root has `data-om-component="realtime-table"` and
  `data-om-realtime-url`, rows have `data-om-table-row-id`, cells `data-om-column` with the same names as the payload
  keys. Never address cells by row and column position.
- `on<T>` does not validate: check the payload in `apply`, pass ids and names through `CSS.escape`, write with
  `textContent`, and ignore rows or columns that are not on the page. Do not add a cache or an update-cell API.
- Updating the DOM changes neither the database nor a framework table's sorting, filtering or internal data. For
  generated tables see the [table reference](../developers/tables.md).

## Publishing from another request or process

The receiving route subscribes to a business stream after checking the user may see it (stream names are routing labels,
not permissions, so never take one straight from the query string): `await stream.subscribe("servers.metrics")`.

Whoever produces the data publishes after its database transaction has committed:

```python
from oldman.web.sse import SSEPublisher


# Load: the MsgspecModel above, moved to an ordinary module both sides import
async def publish_load(load: Load) -> bool:
    return await SSEPublisher.from_settings().publish_stream(
        stream="servers.metrics", event="servers.load", payload=load
    )
```

- Both sides need `web.sse.enabled: true`, `web.sse.redis_alias` naming the same Redis, and the same `core.namespace`
  (the channel is named after it; a Redis database number does not separate Pub/Sub). A non-web service does not get the
  `web` settings generated: declare these nodes in its YAML yourself
  ([configuration](../developers/sse.md#cross-process-configuration)).
- The publisher needs no request and no `app.ctx.sse`, and has nothing to close. Do not add a second publishing API.
- Stream names have at least two dot-separated segments. An encoded message is limited to `web.sse.max_message_size`
  (64 KiB); oversized payloads, bad names and disabled SSE raise.
- `False` means Redis publishing failed; `True` does not mean anyone received it. Report "saved, but delivery failed";
  do not roll back the committed record or report full success.
- Messages sent before the subscription exists or while it is down are lost. When a page needs history, send it first
  and then subscribe, and reload current state on reconnect.
- For one user's own events use `publish_user(user_id=..., event=..., payload=...)`.

## Notifications for a user

Install `oldman.auth` and `oldman.web.messages.notifications` in the service's `apps` and migrate
([setup](../developers/messages.md#installing-persistent-notifications)).

```python
from oldman.i18n import gettext_lazy as _
from oldman.web.messages import MessageLevel
from oldman.web.messages.notifications import NotificationPresentation, notifications


async def tell_export_ready(user_id: int) -> None:
    await notifications.create(
        user_id=user_id,
        title=_("Your export is ready"),
        level=MessageLevel.SUCCESS,
        presentation=NotificationPresentation.TOAST,
        href="/exports",
    )
```

- `create` commits in its own transaction (not your open session): finish the business transaction first. It then
  publishes best-effort; do not create it again because no toast appeared.
- `push` takes the same arguments, stores nothing, requires SSE, and returns only whether Redis accepted it.
- Take `user_id` from the authenticated session or your own records, never from the browser. Do not use unchecked input
  as an HTML body.
- The dashboard's user stream is already installed by `AccountFlow` at `web.account.user_events_url` (`/user-events`)
  when SSE is enabled, and `DashboardPage` consumes it through `<meta name="oldman-user-events-url">`. Do not write
  another subscriber or listen to Redis; topbar and center wiring is in
  [Dashboard/Admin wiring](../developers/messages.md#dashboardadmin-wiring).

## Demo

The demo is a separate repository, <https://github.com/alexliyu7352/oldman-epg-dashboard>. Before running it, prepare
configuration, Redis, migrations, fixtures, an account and assets ([getting started](../users/getting-started.md)).

- `/examples/tables/realtime`: `apps/examples/views/tables.py`, `apps/examples/services.py`,
  `templates/pages/examples/tables/realtime.html`, `frontend/src/components/examples/realtime-table.ts`,
  `frontend/src/pages/examples.ts`. It replays stored samples in a loop, so times going back is expected and new rows
  appear only after reconnecting. It is not a monitoring collector.
- `/examples/charts/realtime`: `apps/examples/views/charts.py`: sends recent samples, then subscribes. A CSRF-protected
  button for signed-in users stores a sample and publishes it from the web request, not from a background service.
- `/examples/notifications/generator`: user notifications. More in the
  [demo index](../users/demo-examples.md#messages-notifications-identity-and-language) and the
  [user guide](../users/messages-and-live-updates.md).

Protocol details: [SSE reference](../developers/sse.md) and
[browser API and recovery](../developers/sse.md#browser-api-and-recovery). Do not infer from one `EventSource` tag that
the whole chain is wired.

## Verify

- The first HTML shows real data and the values then actually change; a "Live" label proves nothing.
- Opening two pages creates no records; only the explicit action writes.
- Enter from another page through the sidebar, not only by direct URL; leave and return: the connection closes and is
  recreated, with no duplicate updates or timers.
- Check no data, a dropped connection, an ended session and an unauthorized user.
- For publishing, check the real database and Redis; calling the `client.on` handler yourself proves nothing.
- A passing static live table does not cover a generated table's paging, sorting or data sync.
- Use your own temporary services, Redis, database and browser, clean them up, and leave the user's running demo alone.
