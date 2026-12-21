import asyncio
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect
from harness import handle, trim, Bridge


class MockModel:
    def __init__(self):
        self.n = 0

    async def close(self):
        pass

    async def call(self, messages, bridge):
        self.n += 1
        bridge.contract = {"paths": ["/app/hello.txt"]}
        if self.n == 1:
            c = NS(
                id="c1",
                function=NS(
                    name="write_text",
                    arguments=json.dumps({"path": "/app/hello.txt", "text": "hello"}),
                ),
                model_extra={},
            )
            return NS(content=None, tool_calls=[c], model_extra={})
        assert any(m.get("role") == "tool" and "true" in m["content"] for m in messages)
        return NS(content="Wrote /app/hello.txt.", tool_calls=[], model_extra={})


class SlowModel(MockModel):
    async def call(self, messages, bridge):
        await asyncio.sleep(100)


TASK = {
    "type": "task",
    "protocol": 1,
    "session": "mock",
    "instruction": "Write hello to /app/hello.txt",
    "workdir": "/app",
    "limits": {"agent_timeout_sec": 60},
    "mcp_servers": [],
}


class TestHarness(unittest.IsolatedAsyncioTestCase):
    async def test_end_to_end(self):
        with (
            patch.dict(os.environ, {"VERITAS_AUDIT": "0"}),
            patch.object(Bridge, "check", return_value={}),
        ):
            await self.exercise_write()

    async def exercise_write(self):
        async with serve(lambda ws: handle(ws, MockModel), "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps(TASK))
                req = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertEqual(req["type"], "write_file")
                self.assertEqual(req["path"], "/app/hello.txt")
                self.assertEqual(req["content_b64"], "aGVsbG8=")
                await ws.send(
                    json.dumps(
                        {"type": "result", "id": req["id"], "ok": True, "size": 5}
                    )
                )
                done = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertEqual(done["type"], "done")
                self.assertIn("/app/hello.txt", done["final_message"])

    async def test_cancel(self):
        async with serve(lambda ws: handle(ws, SlowModel), "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps(TASK))
                await asyncio.sleep(0.05)
                await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
                done = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertEqual(done["type"], "done")
                self.assertIn("cancellation", done["final_message"])

    async def test_mcp_rejects_external(self):
        bridge = Bridge(None, TASK)
        for action in ("mcp_list", "mcp_call"):
            with self.assertRaisesRegex(ValueError, "declared"):
                await bridge.execute(action, {"url": "https://example.com"})

    async def test_context_trim(self):
        bridge = Bridge(None, TASK)
        bridge.summary = "important handoff"
        groups = [
            [
                {
                    "role": "assistant",
                    "content": "a" * 20000,
                    "tool_calls": [{"id": str(i)}],
                },
                {"role": "tool", "tool_call_id": str(i), "content": "b" * 20000},
            ]
            for i in range(10)
        ]
        compact = trim(groups, bridge)
        self.assertIn("important handoff", compact[0][0]["content"])
        self.assertEqual(compact[-1][-1]["tool_call_id"], "9")
        self.assertLess(len(compact), len(groups))


if __name__ == "__main__":
    unittest.main()
