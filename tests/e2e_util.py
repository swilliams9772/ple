"""Helpers for end-to-end tests: start serve.py as a real subprocess on a free
TCP port, wired to the mock model; scripted model policies."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "mocks"))
sys.path.insert(0, ROOT)

from mock_llm import Reply, calls_made, system_text  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Serve(object):
    def __init__(self, base_url, model="gemini-4-neon", env=None):
        self.port = free_port()
        # Local mock servers require no proxy or optional SOCKS libraries.
        e = {k: v for k, v in os.environ.items() if k.lower() not in
             {"all_proxy", "http_proxy", "https_proxy"}}
        e.update({"PORT": str(self.port), "MODEL_NAME": model, "MODEL_BASE_URL": base_url, "MODEL_API_KEY": "test-key",
                  "PYTHONUNBUFFERED": "1", "VERITAS_RETRY_SCALE": "0.01"})
        e.update(env or {})
        self.log = open(os.path.join("/tmp", "serve-%d.log" % self.port), "w")
        self.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "serve.py")], env=e, stdout=self.log, stderr=subprocess.STDOUT)

    @property
    def url(self):
        return "ws://127.0.0.1:%d" % self.port

    async def ready(self, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            try:
                r, w = await asyncio.open_connection("127.0.0.1", self.port)
                w.close()
                return True
            except OSError:
                await asyncio.sleep(0.1)
        raise RuntimeError("serve.py did not listen")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()

    def output(self):
        with open(self.log.name) as f:
            return f.read()


def phase_turn(req):
    """Number of assistant messages already in this request (turn index within the phase)."""
    return sum(1 for m in req.get("messages") or [] if m.get("role") == "assistant")


def script_policy(steps, verify=None, final="All deliverables written and validated."):
    """steps: list of Reply or callables(req)->Reply, played in order during WORK."""
    def policy(req, state):
        sys_t = system_text(req)
        if sys_t.startswith("You are an independent checking engineer"):
            return verify(req) if callable(verify) else Reply(verify or '{"verdict":"pass","defects":[]}')
        last = (req.get("messages") or [{}])[-1].get("content")
        if isinstance(last, str) and ("Context is being condensed" in last or "Time is nearly up" in last):
            return Reply("Handoff / final summary.")
        i = phase_turn(req)
        if i < len(steps):
            s = steps[i]
            return s(req) if callable(s) else s
        return Reply(final)
    return policy


def tool_results(mock):
    """All tool-result contents the harness sent to the model, in order (deduplicated by position)."""
    seen = []
    for r in mock.requests:
        for m in r["body"].get("messages") or []:
            if m.get("role") == "tool":
                seen.append((m.get("tool_call_id"), m.get("content")))
    out = {}
    for cid, c in seen:
        out[cid] = c
    return list(out.values())


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)
