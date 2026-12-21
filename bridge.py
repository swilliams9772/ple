"""PLE serve protocol v1: one Bridge per task connection.

Every request to the task container goes through `Bridge.request`. The bridge
keeps at most `MAX_INFLIGHT` requests outstanding (the evaluator allows 8),
sanitizes strings so a frame can never be malformed, and turns the evaluator's
`cancel` into a `Cancelled` exception for every waiter.
"""

import asyncio
import base64
import json
import time

MAX_INFLIGHT = 7
MAX_FRAME = 16 * 1024 * 1024
MAX_IO = 10_000_000
# write_file payloads are split well below the 10 MB limit (base64 inflates 4/3)
WRITE_CHUNK = 6_000_000


class Cancelled(Exception):
    """The evaluator cancelled the task or the connection closed."""


def clean(text):
    """Return valid UTF-8 text without NUL bytes or unpaired surrogates."""
    if not isinstance(text, str):
        text = str(text)
    return text.encode("utf-8", "replace").decode("utf-8").replace("\0", "")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def b64(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    return base64.b64decode(text or "")


class Bridge:
    def __init__(self, ws, task, clock=time.monotonic):
        self.ws = ws
        self.task = task
        self.clock = clock
        self.start = clock()
        limits = task.get("limits") or {}
        timeout = limits.get("agent_timeout_sec")
        self.untimed = timeout is None
        self.limit = float(timeout) if timeout else 6 * 3600.0
        self.deadline = self.start + max(1.0, self.limit)
        self.exec_cap = int(limits.get("exec_timeout_sec") or 600)
        self.max_output = int(limits.get("max_output_bytes") or 100_000)
        self.max_write = int(limits.get("max_write_bytes") or MAX_IO)
        self.workdir = task.get("workdir") or "/app"
        self.mcp_servers = [s for s in task.get("mcp_servers") or [] if s.get("url")]
        self.pending = {}
        self.counter = 0
        self.slots = asyncio.Semaphore(MAX_INFLIGHT)
        self.cancelled = asyncio.Event()
        self.closed = False
        self.done_sent = False
        self.send_lock = asyncio.Lock()
        self.stats = {"requests": 0, "errors": 0, "bytes_in": 0, "bytes_out": 0}

    def remaining(self):
        return self.deadline - self.clock()

    def elapsed(self):
        return self.clock() - self.start

    async def send(self, msg):
        text = dump(msg)
        if len(text.encode("utf-8")) > MAX_FRAME - 1024:
            raise ValueError("frame too large")
        async with self.send_lock:
            await self.ws.send(text)
        self.stats["bytes_out"] += len(text)

    async def receive(self):
        """Dispatch evaluator frames until cancel or close."""
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if kind == "cancel":
                    self.cancelled.set()
                    break
                if kind == "result":
                    fut = self.pending.get(msg.get("id"))
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
        except Exception:
            pass
        finally:
            self.cancelled.set()
            self.closed = True
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(Cancelled("cancelled"))

    async def request(self, kind, timeout=None, **fields):
        """Send one request and wait for its result (or Cancelled)."""
        if self.cancelled.is_set():
            raise Cancelled("cancelled")
        for key in ("command", "path", "url"):
            if key in fields:
                fields[key] = clean(fields[key])
                if not fields[key]:
                    raise ValueError("empty " + key)
        async with self.slots:
            self.counter += 1
            rid = "v" + str(self.counter)
            fut = asyncio.get_running_loop().create_future()
            self.pending[rid] = fut
            self.stats["requests"] += 1
            try:
                await self.send({"type": kind, "id": rid, **fields})
                wait = max(1.0, self.remaining() + 5) if timeout is None else timeout
                cancel = asyncio.ensure_future(self.cancelled.wait())
                try:
                    done, _ = await asyncio.wait(
                        {fut, cancel}, timeout=wait, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    cancel.cancel()
                if fut in done:
                    result = fut.result()
                    if result.get("ok") is False:
                        self.stats["errors"] += 1
                        if "cancelled" in str(result.get("error", "")).lower():
                            raise Cancelled(result.get("error"))
                    return result
                if self.cancelled.is_set():
                    raise Cancelled("cancelled")
                raise TimeoutError(kind + " request timed out")
            finally:
                self.pending.pop(rid, None)

    async def exec(self, command, timeout_sec=120, budget=None):
        """Run bash in the task container; timeout clamped to limits and budget."""
        limit = min(int(timeout_sec or 120), self.exec_cap)
        horizon = self.remaining() - 3 if budget is None else budget
        limit = max(1, min(limit, int(horizon)))
        r = await self.request(
            "exec", command=command, timeout_sec=limit, timeout=limit + 30
        )
        out = r.get("output") or ""
        self.stats["bytes_in"] += len(out)
        return {
            "exit_code": r.get("exit_code", -1 if r.get("ok") is False else 0),
            "output": out if r.get("ok") is not False else (r.get("error") or out),
            "truncated": bool(r.get("truncated")),
            "timed_out": bool(r.get("timed_out")),
        }

    async def read_bytes(self, path):
        r = await self.request("read_file", path=path, timeout=180)
        if not r.get("ok"):
            raise FileNotFoundError(r.get("error") or "read failed: " + path)
        data = unb64(r.get("content_b64"))
        self.stats["bytes_in"] += len(data)
        return data, bool(r.get("truncated")), int(r.get("size") or len(data))

    async def write_bytes(self, path, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if len(data) > 64 * MAX_IO:
            raise ValueError("refusing to write more than 640 MB")
        chunks = [data[i : i + WRITE_CHUNK] for i in range(0, len(data), WRITE_CHUNK)]
        for i, chunk in enumerate(chunks or [b""]):
            r = await self.request(
                "write_file",
                path=path,
                content_b64=b64(chunk),
                append=i > 0,
                timeout=240,
            )
            if not r.get("ok"):
                raise OSError(r.get("error") or "write failed: " + path)
        return len(data)

    async def http(self, url, method="POST", headers=None, body=b"", timeout_sec=120):
        r = await self.request(
            "http",
            url=url,
            method=method,
            headers=headers or {},
            body_b64=b64(body),
            timeout_sec=min(600, max(1, int(timeout_sec))),
            timeout=min(600, max(1, int(timeout_sec))) + 30,
        )
        return r

    async def log(self, text):
        try:
            await self.send({"type": "log", "text": clean(text)[:4000]})
        except Exception:
            pass

    async def usage(self, model, inp, out, cached):
        def n(x):
            return max(0, min(int(x or 0), 2**53 - 1))

        try:
            await self.send(
                {
                    "type": "usage",
                    "model": model,
                    "input_tokens": n(inp),
                    "output_tokens": n(out),
                    "cache_read_tokens": n(cached),
                }
            )
        except Exception:
            pass

    async def done(self, final_message):
        if self.done_sent:
            return
        self.done_sent = True
        text = clean(final_message or "Task ended without a summary.")
        if len(text.encode("utf-8")) > 900_000:
            text = text[:300_000] + "\n[final message truncated]"
        await self.send({"type": "done", "final_message": text})
