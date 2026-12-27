"""One running server for tests that need several requests at the same time."""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from oldman_server import OldmanServer


@asynccontextmanager
async def served(app: OldmanServer) -> AsyncIterator[tuple[str, int]]:
    """Serve ``app`` on a free port of this machine; yields its host and port."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = await app.create_server(sock=sock, access_log=False, return_asyncio_server=True)
    try:
        assert server is not None
        await server.startup()
        serving = server.start_serving()  # The server types these as maybe None: it returns None before the server exists.
        assert serving is not None
        await serving
        yield sock.getsockname()
    finally:
        if server is not None:
            server.close()
            closed = server.wait_closed()
            if closed is not None:
                await closed
        sock.close()
