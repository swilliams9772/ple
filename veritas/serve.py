"""PLE protocol server; all task actions go through the evaluator."""

import asyncio
import os
from websockets.asyncio.server import serve
from harness import handle


async def main():
    async with serve(
        handle,
        "0.0.0.0",
        int(os.environ.get("PORT", "8080")),
        max_size=16 * 1024 * 1024,
        ping_interval=None,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
