"""Execute the same protocol tests with real RFC6455 frames and no TCP listener."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from websockets.protocol import Protocol, Side
from websockets.frames import Opcode
import test_harness, test_veritas


class Socket:
    def __init__(self, side):
        self.protocol = Protocol(side)
        self.inbox = asyncio.Queue()

    async def send(self, message):
        self.protocol.send_text(message.encode())
        for data in self.protocol.data_to_send():
            self.peer.protocol.receive_data(data)
            for event in self.peer.protocol.events_received():
                if event.opcode != Opcode.TEXT:
                    raise ValueError("expected text")
                await self.peer.inbox.put(bytes(event.data).decode())

    async def recv(self):
        return await self.inbox.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()


@asynccontextmanager
async def serve(handler, *args):
    global client
    client = Socket(Side.CLIENT)
    server = Socket(Side.SERVER)
    client.peer = server
    server.peer = client
    task = asyncio.create_task(handler(server))
    try:
        yield SimpleNamespace(
            sockets=[SimpleNamespace(getsockname=lambda: ("memory", 1))]
        )
    finally:
        await asyncio.wait_for(task, 5)


@asynccontextmanager
async def connect(url):
    yield client


if __name__ == "__main__":
    suite = unittest.TestSuite()
    for mod in [test_harness, test_veritas]:
        mod.serve, mod.connect = serve, connect
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(mod))
    print(
        "Transport: websockets Sans-I/O frames, mocked evaluator and model, no TCP or API."
    )
    raise SystemExit(
        not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()
    )
