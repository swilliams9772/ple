"""PLE serve entry point: one WebSocket connection per task, protocol v1.

Listens on 0.0.0.0:$PORT (default 8765). Each connection receives a `task`
message and is handled by harness.handle, which always ends with `done`.
"""

import asyncio
import logging
import os
import sys

from websockets.asyncio.server import serve

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness  # noqa: E402

MAX_FRAME = 16 * 1024 * 1024


async def on_connect(ws):
    await harness.handle(ws)


async def main():
    port = int(os.environ.get("PORT") or 8765)
    async with serve(on_connect, "0.0.0.0", port, max_size=MAX_FRAME, ping_interval=None, close_timeout=10) as server:
        logging.info("veritas listening on :%d", port)
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
