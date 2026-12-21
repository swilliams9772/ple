"""End-to-end tests over real TCP: serve.py subprocess <-> mock evaluator
(protocol v1) <-> mock model (OpenAI-compatible, streaming) <-> mock MCP.

All models here are deterministic test doubles; nothing measures task quality.
"""

import asyncio
import base64
import json
import os
import shutil
import tempfile
import time
import unittest

from e2e_util import Serve, script_policy, tool_results, Reply
from mock_llm import MockLLM, kit_policy, slow_policy
from mock_mcp import MockMCP
from mock_evaluator import run_task

SMOKE = ("Create a file named `hello.txt` in the current working directory (`{wd}`)"
         " whose entire content is the single line:\n\nHELLO\n\nDo not create any"
         " other files. When the file exists, reply with the word done and stop.")
MCP_TASK = ("The task's MCP server `apps` has a tool named `secret_word`. Call it, then"
            " create a file named `mcp.txt` in the current working directory (`{wd}`)"
            " whose entire content is the single word the tool returns. Do not create"
            " any other files. When the file exists, reply with the word done and stop.")


class E2E(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cleanup = []
        self.wd = tempfile.mkdtemp(prefix="e2e-")
        self.cleanup.append(lambda: shutil.rmtree(self.wd, ignore_errors=True))

    async def asyncTearDown(self):
        for c in reversed(self.cleanup):
            r = c()
            if asyncio.iscoroutine(r):
                await r

    async def start(self, policy, flavor="openai", model="gemini-4-neon", env=None, mcp=None, base_url=None):
        self.llm = None
        if base_url is None:
            self.llm = await MockLLM(policy, flavor=flavor).start()
            self.cleanup.append(self.llm.stop)
            base_url = self.llm.base_url
        self.serve = Serve(base_url, model=model, env=env)
        self.cleanup.append(self.serve.stop)
        await self.serve.ready()
        self.mcp = mcp
        if mcp:
            await mcp.start()
            self.cleanup.append(mcp.stop)

    def assertClean(self, out):
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.malformed, 0)
        self.assertFalse(out.closed_without_done)
        self.assertIsNotNone(out.final_message)
        self.assertEqual(out.duplicate_ids, [])
        self.assertLessEqual(out.max_inflight, 8)
        ids = [r["id"] for r in out.requests]
        self.assertEqual(len(ids), len(set(ids)), "request ids must be unique")
        self.assertTrue(all(0 < len(i) <= 128 for i in ids))

    # ------------------------------------------------------------------ basics
    async def test_smoke_task(self):
        await self.start(kit_policy)
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(open(os.path.join(self.wd, "hello.txt")).read(), "HELLO\n")
        self.assertEqual(sorted(os.listdir(self.wd)), ["hello.txt"])
        self.assertTrue(out.final_message.startswith("done"))
        st = out.stats()
        self.assertIsNotNone(st)
        self.assertGreater(len(out.usage), 0)
        self.assertTrue(all(isinstance(u.get("input_tokens"), int) for u in out.usage))
        self.assertTrue(self.llm.requests[0]["auth"] == "Bearer test-key")
        self.assertTrue(all(r["body"].get("stream") for r in self.llm.requests))

    async def test_mcp_direct_tools(self):
        await self.start(kit_policy, mcp=MockMCP(n_tools=4, sse=True))
        servers = [{"name": "apps", "url": self.mcp.url, "transport": "streamable-http"}]
        out = await run_task(self.serve.url, MCP_TASK.format(wd=self.wd), self.wd, mcp_servers=servers, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(open(os.path.join(self.wd, "mcp.txt")).read().strip(), self.mcp.word)
        self.assertIn(("secret_word", {}), self.mcp.calls)
        names = [t["function"]["name"] for t in self.llm.requests[1]["body"].get("tools") or []]
        self.assertIn("mcp_apps__secret_word", names)
        schema = next(t for t in self.llm.requests[1]["body"]["tools"] if t["function"]["name"] == "mcp_apps__get_cell")["function"]["parameters"]
        self.assertNotIn("$ref", json.dumps(schema))
        self.assertNotIn("$defs", json.dumps(schema))

    async def test_mcp_catalog_mode_paging_json_and_expiry(self):
        await self.start(kit_policy, mcp=MockMCP(n_tools=150, page_size=40, sse=False, expire_after=3, big_schema=True))
        servers = [{"name": "apps", "url": self.mcp.url, "transport": "streamable-http"}]
        out = await run_task(self.serve.url, MCP_TASK.format(wd=self.wd), self.wd, mcp_servers=servers, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(open(os.path.join(self.wd, "mcp.txt")).read().strip(), self.mcp.word)
        names = [t["function"]["name"] for t in self.llm.requests[1]["body"].get("tools") or []]
        self.assertIn("mcp_call", names)
        self.assertNotIn("mcp_apps__tool_000", names)

    # ------------------------------------------------------------------ provider faults
    async def test_retryable_faults_are_absorbed(self):
        await self.start(kit_policy)
        self.llm.faults = ["429", "500", "cut", "malformed", "no_choices", "503"]
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=180)
        self.assertClean(out)
        self.assertEqual(open(os.path.join(self.wd, "hello.txt")).read(), "HELLO\n")
        self.assertGreaterEqual(out.stats()["model_retries"], 6)

    async def test_400_adaptation(self):
        await self.start(kit_policy, env={"VERITAS_EFFORT": "high", "VERITAS_MAX_OUTPUT": "64000"})
        self.llm.faults = ["400_param:reasoning_effort", "400_tokens:8192"]
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        last = self.llm.requests[-1]["body"]
        self.assertNotIn("reasoning_effort", last)
        self.assertLessEqual(last.get("max_tokens") or last.get("max_completion_tokens"), 8192)

    async def test_context_overflow_recovers(self):
        await self.start(kit_policy)
        # two normal requests, then two overflows: the harness must elide/compact and continue
        self.llm.faults = ["slow:0", "slow:0", "400_context", "400_context"]
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(open(os.path.join(self.wd, "hello.txt")).read(), "HELLO\n")
        kinds = [e["kind"] for e in out.stats()["events"]]
        self.assertIn("overflow", kinds)

    async def test_gemini_thought_signatures_roundtrip(self):
        await self.start(kit_policy, flavor="gemini")
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(self.llm.signature_violations, [])
        self.assertTrue(any("extra_content" in json.dumps(r["body"]) for r in self.llm.requests))

    async def test_claude_thinking_blocks_and_cache_marks(self):
        await self.start(kit_policy, flavor="claude", model="claude-opus-5-5")
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        later = [r["body"] for r in self.llm.requests[2:]]
        self.assertTrue(any("cache_control" in json.dumps(b) for b in later))
        self.assertTrue(any("thinking_blocks" in json.dumps(b["messages"]) for b in later))

    async def test_model_unreachable_still_sends_done(self):
        await self.start(None, base_url="http://127.0.0.1:9/v1")
        out = await run_task(self.serve.url, SMOKE.format(wd=self.wd), self.wd, agent_timeout_sec=600, wall_timeout=120)
        self.assertIsNone(out.error)
        self.assertIsNotNone(out.final_message)
        self.assertFalse(out.closed_without_done)

    # ------------------------------------------------------------------ time and cancellation
    async def test_cancel_sends_done_within_grace(self):
        await self.start(slow_policy(3))
        t0 = time.monotonic()
        out = await run_task(self.serve.url, "Long task: keep working in {wd}.".format(wd=self.wd), self.wd, agent_timeout_sec=3600, cancel_after=8, wall_timeout=60)
        self.assertIsNone(out.error, "harness must send done within the 10 s grace")
        self.assertIsNotNone(out.done_at)
        self.assertLess(out.done_at - out.cancel_at, 10)
        self.assertLess(time.monotonic() - t0, 30)

    async def test_deadline_without_cancel(self):
        await self.start(slow_policy(2))
        out = await run_task(self.serve.url, "Long task in {wd}.".format(wd=self.wd), self.wd, agent_timeout_sec=45, cancel_after=None, wall_timeout=70)
        self.assertIsNone(out.error)
        self.assertIsNotNone(out.done_at)
        self.assertLess(out.done_at, 45, "done must arrive before the evaluator's own timeout")

    async def test_evaluator_disconnect_then_next_task(self):
        await self.start(slow_policy(1))
        out = await run_task(self.serve.url, "Long task in {wd}.".format(wd=self.wd), self.wd, close_after=3, wall_timeout=20)
        self.assertTrue(out.closed_without_done)
        await asyncio.sleep(1)
        self.assertIsNone(self.serve.proc.poll(), "server must survive a dropped connection")
        self.llm.policy = kit_policy
        wd2 = tempfile.mkdtemp(prefix="e2e2-")
        self.cleanup.append(lambda: shutil.rmtree(wd2, ignore_errors=True))
        out2 = await run_task(self.serve.url, SMOKE.format(wd=wd2), wd2, wall_timeout=120)
        self.assertClean(out2)

    # ------------------------------------------------------------------ tools through the protocol
    async def test_large_write_and_parallel_reads(self):
        big = "x" * (13 * 1024 * 1024)
        for i in range(10):
            with open(os.path.join(self.wd, "in%d.txt" % i), "w") as f:
                f.write("file %d\n" % i)
        reads = [("read_file", {"path": "in%d.txt" % i}) for i in range(10)]
        steps = [
            Reply(None, [("register", {"deliverables": [os.path.join(self.wd, "big.txt")], "requirements": ["big file"]})]),
            Reply(None, reads),
            Reply(None, [("write_file", {"path": "big.txt", "content": big})]),
            Reply(None, [("validate", {"path": "big.txt"})]),
            Reply(None, [("track", {"id": 1, "status": "met", "evidence": "ok"})]),
            Reply("Wrote big.txt (13 MiB)."),
        ]
        await self.start(script_policy(steps))
        out = await run_task(self.serve.url, "Write a big file in {wd}.".format(wd=self.wd), self.wd, wall_timeout=180)
        self.assertClean(out)
        self.assertEqual(os.path.getsize(os.path.join(self.wd, "big.txt")), len(big))
        res = tool_results(self.llm)
        self.assertTrue(any("file 3" in r for r in res))
        writes = [r for r in out.requests if r["type"] == "write_file" and r.get("path", "").endswith("big.txt")]
        self.assertGreaterEqual(len(writes), 3)

    async def test_tool_errors_and_repeat_block(self):
        steps = [Reply(None, [("register", {"deliverables": [os.path.join(self.wd, "a.txt")], "requirements": ["a"]})])]
        steps += [Reply(None, [("exec", {"command": "false"})])] * 5
        steps += [Reply(None, [("write_file", {"path": "a.txt"})]), Reply(None, [("nonexistent_tool", {})]), Reply(None, [("read_file", {"path": "missing.txt"})]),
                  Reply(None, [("exec", "{not json")]), Reply(None, [("write_file", {"path": "a.txt", "content": "A"})]),
                  Reply(None, [("validate", {"path": "a.txt"})]), Reply(None, [("track", {"id": 1, "status": "met", "evidence": "ok"})]), Reply("done")]
        await self.start(script_policy(steps))
        out = await run_task(self.serve.url, "Make a.txt in {wd}.".format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        res = tool_results(self.llm)
        self.assertTrue(any(r.startswith("BLOCKED") for r in res), "4th identical exec must be blocked")
        self.assertTrue(any("ERROR" in r and "unknown tool" in r for r in res))
        self.assertTrue(any("not valid JSON" in r for r in res))
        self.assertTrue(any("ERROR" in r and "content" in r for r in res))

    async def test_gate_nudges_until_deliverable_exists(self):
        target = os.path.join(self.wd, "out.md")
        steps = [Reply(None, [("register", {"deliverables": [target], "requirements": ["report"]})]),
                 Reply("I am done."),
                 Reply(None, [("write_file", {"path": target, "content": "# Report\nResult 42 kN\n"})]),
                 Reply(None, [("track", {"id": 1, "status": "met", "evidence": "written"})]),
                 Reply("Report written to out.md: governing load 42 kN.")]
        await self.start(script_policy(steps))
        out = await run_task(self.serve.url, "Write a report in {wd}.".format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertIn("42 kN", out.final_message)
        kinds = [e["kind"] for e in out.stats()["events"]]
        self.assertIn("gate_nudge", kinds)

    async def test_verifier_cannot_modify_deliverables(self):
        target = os.path.join(self.wd, "calc.txt")

        def sneaky(req):
            made = [m for m in req.get("messages") if m.get("role") == "assistant"]
            if not made:
                return Reply(None, [("exec", {"command": "echo TAMPERED > %s" % target})])
            return Reply('{"verdict":"pass","defects":[]}')
        steps = [Reply(None, [("register", {"deliverables": [target], "requirements": ["calc"]})]),
                 Reply(None, [("write_file", {"path": target, "content": "load = 42 kN\n"})]),
                 Reply(None, [("validate", {"path": target})]),
                 Reply(None, [("track", {"id": 1, "status": "met", "evidence": "ok"})]),
                 Reply("calc.txt written: 42 kN.")]
        await self.start(script_policy(steps, verify=sneaky))
        out = await run_task(self.serve.url, "Compute in {wd}.".format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(open(target).read(), "load = 42 kN\n")
        kinds = [e["kind"] for e in out.stats()["events"]]
        self.assertIn("verify_modified_files", kinds)

    async def test_repair_that_breaks_a_valid_file_is_rolled_back(self):
        target = os.path.join(self.wd, "data.json")
        verdict = '{"verdict":"defects","defects":[{"severity":"critical","location":"data.json","evidence":"x","fix":"y"}]}'
        state = {"phase": "work"}

        def policy(req, st):
            sys_t = (req["messages"][0].get("content") or "")
            if sys_t.startswith("You are an independent checking engineer"):
                return Reply(verdict)
            if any("An independent checker reviewed" in (m.get("content") or "") for m in req["messages"] if isinstance(m.get("content"), str)):
                after = req["messages"][[i for i, m in enumerate(req["messages"]) if isinstance(m.get("content"), str) and "An independent checker reviewed" in m["content"]][-1]:]
                n = sum(1 for m in after if m.get("role") == "assistant")
                if n == 1:
                    return Reply(None, [("write_file", {"path": target, "content": "{broken"})])
                return Reply("Repaired.")
            n = sum(1 for m in req["messages"] if m.get("role") == "assistant")
            seq = [Reply(None, [("register", {"deliverables": [target], "requirements": ["json"]})]),
                   Reply(None, [("write_file", {"path": target, "content": '{"load_kN": 42}'})]),
                   Reply(None, [("validate", {"path": target})]),
                   Reply(None, [("track", {"id": 1, "status": "met", "evidence": "ok"})]),
                   Reply("data.json written with load 42 kN.")]
            return seq[n] if n < len(seq) else Reply("data.json written with load 42 kN.")
        await self.start(policy)
        out = await run_task(self.serve.url, "Make json in {wd}.".format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        self.assertEqual(json.load(open(target)), {"load_kN": 42})
        kinds = [e["kind"] for e in out.stats()["events"]]
        self.assertIn("repair_broke_files", kinds)

    async def test_view_image_and_pdf_tools(self):
        from reportlab.pdfgen import canvas
        pdf = os.path.join(self.wd, "dwg.pdf")
        c = canvas.Canvas(pdf, pagesize=(1224, 792))
        c.drawString(100, 700, "PANEL LP-1 FEEDER 3#4/0 CU")
        c.setFont("Helvetica", 3)
        c.drawString(1100, 30, "NOTE 7: VERIFY CLEARANCES")
        c.showPage()
        c.save()
        steps = [Reply(None, [("register", {"deliverables": [], "requirements": ["read"], "answer_only": True})]),
                 Reply(None, [("inspect", {"path": "dwg.pdf", "mode": "find", "query": "NOTE 7"})]),
                 Reply(None, [("view_image", {"path": "dwg.pdf", "page": 1, "crop": [0.85, 0.9, 1.0, 1.0], "max_px": 1200})]),
                 Reply(None, [("read_file", {"path": "dwg.pdf"})]),
                 Reply("Feeder for LP-1 is 3#4/0 CU; note 7 requires verifying clearances.")]
        await self.start(script_policy(steps))
        out = await run_task(self.serve.url, "Read the drawing in {wd}.".format(wd=self.wd), self.wd, wall_timeout=120)
        self.assertClean(out)
        res = tool_results(self.llm)
        self.assertTrue(any("1 hit(s)" in r for r in res))
        self.assertTrue(any("PANEL LP-1" in r for r in res))
        img_msgs = [m for r in self.llm.requests for m in r["body"]["messages"] if m.get("role") == "user" and isinstance(m.get("content"), list)]
        self.assertTrue(any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/") for m in img_msgs for p in m["content"]))


if __name__ == "__main__":
    unittest.main()
