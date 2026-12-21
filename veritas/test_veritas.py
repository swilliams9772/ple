import asyncio, os, unittest, json, sys, subprocess, tempfile, zipfile, base64
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock
import httpx
from harness import (
    Bridge,
    Model,
    solve,
    parse_rpc,
    actions,
    replay,
    encode,
    handle,
)
from validator import verify, promote
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect


def call(name, **kw):
    return NS(id=name, function=NS(name=name, arguments=json.dumps(kw)), model_extra={})


def message(text, *calls):
    return NS(content=text, tool_calls=calls, model_extra={})


class Fake:
    def __init__(self, *messages):
        self.messages = iter(messages)
        self.phases = []

    async def call(self, m, b):
        self.phases.append(b.phase)
        return next(self.messages)

    async def close(self):
        pass


TASK = dict(
    type="task",
    protocol=1,
    instruction="Create a file",
    limits={"agent_timeout_sec": 90},
    mcp_servers=[{"url": "http://localhost/mcp/"}],
)


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.b = Bridge(None, TASK)
        p = patch.dict(
            os.environ, {"VERITAS_AUDIT": "1", "VERITAS_TOKEN_BUDGET": "750000"}
        )
        p.start()
        self.addCleanup(p.stop)

    async def test_full_protocol(self):
        f = Fake(
            message(
                "",
                call("register", paths=["x.txt"], requirements="hello"),
                call("write_text", path="x.txt", text="hello"),
            ),
            message("done"),
            message("PASS verified"),
        )
        async with serve(lambda ws: handle(ws, lambda: f), "127.0.0.1", 0) as server:
            async with connect(
                "ws://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
            ) as ws:
                await ws.send(json.dumps(TASK))
                req = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertEqual(req["type"], "write_file")
                await ws.send(json.dumps(dict(type="result", id=req["id"], ok=True)))
                req = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertEqual(req["type"], "exec")
                await ws.send(
                    json.dumps(
                        dict(
                            type="result",
                            id=req["id"],
                            exit_code=0,
                            output='{"sha256":"abc"}',
                        )
                    )
                )
                done = json.loads(await asyncio.wait_for(ws.recv(), 3))
                self.assertIn("PASS", done["final_message"])
                self.assertEqual(f.phases, ["author", "author", "review"])

    async def test_premature(self):
        with patch.dict(os.environ, {"VERITAS_AUDIT": "0"}):
            self.assertIn(
                "Incomplete", await solve(self.b, Fake(*[message("I will start")] * 3))
            )

    async def test_answer(self):
        f = Fake(
            message(
                "", call("register", paths=[], requirements="answer", answer_only=True)
            ),
            message("42"),
        )
        self.assertEqual(await solve(self.b, f), "42")

    async def test_no_drop(self):
        b = self.b
        await b.execute("register", dict(paths=["out"], requirements="a"))
        with self.assertRaises(ValueError):
            await b.execute(
                "register", dict(paths=[], requirements="a", answer_only=True)
            )
        b.check = AsyncMock(side_effect=ValueError("missing"))
        self.assertIn("validation failed", await b.completion())

    async def test_review_guard(self):
        for phase in ("review", "repair"):
            self.b.phase = phase
            for n in ("exec", "write_text", "mcp_call", "register"):
                with self.assertRaises(ValueError):
                    await self.b.execute(n, {})

    async def test_budget(self):
        b = self.b
        b.budget = 100

        class Charged:
            async def call(self, m, b):
                b.tokens += 10
                b.contract = {"paths": ["out"]}
                return message("PASS" if b.phase == "review" else "done")

        b.check = AsyncMock(return_value={})
        b.verified = {"out": {"sha256": "test"}}
        b.tokens = 59
        await solve(b, Charged())
        self.assertEqual(b.phase, "review")
        self.assertEqual(b.tokens, 79)

    async def test_metadata(self):
        c = call("checkpoint", summary="abc")
        c.model_extra = {"extra_content": {"google": {"thought_signature": "sig"}}}
        self.assertEqual(
            replay(message("", c))["tool_calls"][0]["extra_content"],
            c.model_extra["extra_content"],
        )

    async def test_mcp(self):
        b = self.b
        requests = []

        async def rpc(typ, **r):
            requests.append(r)
            data = json.loads(base64.b64decode(r["body_b64"]))
            i = len(requests)
            reply = [
                dict(protocolVersion="2025-06-18"),
                {},
                dict(tools=[{"name": "list"}]),
                dict(content=["yes"]),
            ][i - 1]
            return dict(
                ok=True,
                status=202 if i == 2 else 200,
                headers={"mcp-session-id": "abc"},
                body_b64=encode(
                    "data: "
                    + json.dumps(dict(id=data.get("id"), result=reply))
                    + "\n\n"
                ),
            )

        b.request = rpc
        a = TASK["mcp_servers"][0]
        self.assertIn("list", (await b.execute("mcp_list", a))[0])
        await b.execute("mcp_list", a)
        await b.execute("mcp_call", dict(a, name="list", arguments_json="{}"))
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[1]["headers"]["Mcp-Session-Id"], "abc")
        self.assertIn("MCP-Protocol-Version", requests[3]["headers"])

    async def test_bad_rpc(self):
        for raw in ("{}", '{"id":1,"error":"failure"}', "data: [DONE]"):
            with self.assertRaises(ValueError):
                parse_rpc(raw, 1)

    async def test_image(self):
        self.b.request = AsyncMock(return_value=dict(ok=True, content_b64="YQ=="))
        self.assertEqual(
            (await self.b.execute("view_image", {"path": "foo.png"}))[1],
            "data:image/png;base64,YQ==",
        )

    async def test_repeated_action(self):
        self.b.request = AsyncMock(return_value={"exit_code": 0})
        results = await actions(self.b, [call("exec", command="foo")] * 4)
        self.assertIn("blocked", results[-1][0])

    async def test_provider(self):
        b = self.b
        b.send = AsyncMock()

        async def handler(req):
            self.assertIn("tools", json.loads(req.content))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 10,
                        "prompt_tokens_details": {"cached_tokens": 45},
                    },
                },
            )

        with patch.dict(
            os.environ,
            {
                "MODEL_NAME": "test",
                "MODEL_BASE_URL": "https://example.invalid/v1",
                "MODEL_API_KEY": "test",
            },
        ):
            m = Model()
            await m.close()
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                m.client = client
                self.assertEqual((await m.call([], b)).content, "ok")
                self.assertEqual((b.tokens, b.cached), (110, 45))

    async def test_parallel(self):
        seen = []

        async def request(typ, **a):
            seen.append(a["path"])
            await asyncio.sleep(0.01)
            return dict(ok=True, content_b64="YQ==")

        self.b.request = request
        r = await actions(
            self.b, [call("view_image", path=f"{i}.png") for i in range(8)]
        )
        self.assertEqual(len(seen), 8)
        self.assertTrue(all(v[1] for v in r))


class Validator(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = Path(d.name) / "a.json"
        self.p.write_text('{"x":1}')
        self.q = self.p.with_name("b.json")
        self.q.write_text('{"x":2}')

    def test_atomic(self):
        a, b = [verify(p)["sha256"] for p in (self.p, self.q)]
        with self.assertRaises(ValueError):
            promote(self.p, self.q, a, "stale")
        self.assertEqual(verify(self.p)["sha256"], a)
        promote(self.p, self.q, a, b)
        self.assertEqual(verify(self.p)["sha256"], b)

    def test_corrupt(self):
        for raw in ["", "{", "NaN"]:
            self.q.write_text(raw)
            with self.assertRaises(ValueError):
                verify(self.q)

    def test_excel(self):
        p = self.p.with_suffix(".xlsx")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
            z.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet xmlns="test"><row><c><f>A1</f><v/></c><c t="e"><v>#REF!</v></c></row></worksheet>',
            )
        info = verify(p)
        self.assertEqual((info["uncached_or_blank"], info["excel_errors"]), (1, 1))

    def test_utf8(self):
        from harness import SLICE

        self.q.write_text("a€b")
        for offset, n, expected in [(0, 3, "a"), (1, 3, "€"), (4, 3, "b")]:
            r = subprocess.check_output(
                [sys.executable, "-c", SLICE, json.dumps([str(self.q), offset, n])]
            )
            self.assertEqual(json.loads(r)["text"], expected)


class Engineering(unittest.TestCase):
    def test_enumeration(self):
        import random, itertools
        from engineering import select

        rng = random.Random(19)
        for i in range(300):
            with self.subTest(i=i):
                groups = {
                    name: [
                        dict(
                            id=j,
                            cost=rng.randrange(1, 101),
                            margins={"limit": rng.randrange(-3, 5)},
                        )
                        for j in range(4)
                    ]
                    for name in "abc"
                }
                expected = min(
                    (
                        sum(c["cost"] for c in combo)
                        for combo in itertools.product(*groups.values())
                        if all(c["margins"]["limit"] >= 0 for c in combo)
                    ),
                    default=None,
                )
                actual = select(dict(groups=groups, constraints=["limit"]))
                self.assertEqual(actual.get("cost"), expected)

    def test_balance(self):
        from engineering import balance

        for i in range(1, 101):
            with self.subTest(i=i):
                r = balance(dict(unit="N", terms=[2 * i, -i, -i], absolute_tolerance=0))
                self.assertTrue(r["passed"])
        with self.assertRaises(ValueError):
            balance(dict(unit="W", terms=["nan"], absolute_tolerance=1))

    def test_paired(self):
        from analysis import paired, weighted

        rows = [
            dict(variant=v, task=t, discipline=t, score=s, run="1")
            for v, s in [("a", 0), ("b", 1)]
            for t in ["civil", "mechanical", "electrical", "structural"]
        ]
        self.assertEqual(weighted(rows), 0.5)
        self.assertEqual(list(paired(rows))[0][3:], [1, 1, 1])
        with self.assertRaises(ValueError):
            list(paired(rows[:-1]))
