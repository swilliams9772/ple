"""Protocol-v1 evaluator (TEST DOUBLE) over a real WebSocket connection.

Executes the harness's exec/read_file/write_file/http requests locally:
commands run with `bash -c` in a temporary workdir, http goes to local mock
MCP servers. Enforces the documented limits and records every frame so tests
can assert on request ids, concurrency, malformed frames and timing.
"""

import asyncio
import base64
import json
import os
import subprocess
import time
import urllib.request

import websockets

MAX_OUTPUT = 100_000
MAX_WRITE = 10_000_000
MAX_INFLIGHT = 8
MAX_FRAME = 16 * 1024 * 1024


class Outcome(object):
    def __init__(self):
        self.final_message = None
        self.error = None
        self.logs = []
        self.usage = []
        self.requests = []
        self.malformed = 0
        self.max_inflight = 0
        self.done_at = None
        self.cancel_at = None
        self.closed_without_done = False
        self.duplicate_ids = []
        self.frames_after_done = 0

    def stats(self):
        for line in self.logs:
            if line.startswith("veritas_stats "):
                return json.loads(line[len("veritas_stats "):])
        return None


def _resolve(workdir, path):
    return path if os.path.isabs(path) else os.path.join(workdir, path)


def run_exec(workdir, command, timeout):
    try:
        p = subprocess.run(["bash", "-c", command], cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        out, code, timed = p.stdout, p.returncode, False
    except subprocess.TimeoutExpired as e:
        out, code, timed = e.output or b"", 124, True
    text = out.decode("utf-8", "replace")
    raw = text.encode()
    truncated = len(raw) > MAX_OUTPUT
    if truncated:
        text = raw[: MAX_OUTPUT // 2].decode("utf-8", "ignore") + "\n...\n" + raw[-MAX_OUTPUT // 2:].decode("utf-8", "ignore")
    return {"exit_code": code, "output": text, "truncated": truncated, "timed_out": timed}


def run_http(req, mcp_urls):
    url = req.get("url") or ""
    if not any(url.startswith(u.rstrip("/")) for u in mcp_urls):
        return {"ok": False, "error": "url does not match the task's mcp_servers"}
    body = base64.b64decode(req.get("body_b64") or "") if req.get("body_b64") else None
    r = urllib.request.Request(url, data=body, method=req.get("method") or "GET", headers=req.get("headers") or {})
    try:
        with urllib.request.urlopen(r, timeout=min(600, req.get("timeout_sec") or 120)) as resp:
            data = resp.read()
            return {"ok": True, "status": resp.status, "headers": dict(resp.headers), "body_b64": base64.b64encode(data).decode(), "truncated": False}
    except urllib.error.HTTPError as e:
        data = e.read()
        return {"ok": True, "status": e.code, "headers": dict(e.headers), "body_b64": base64.b64encode(data).decode(), "truncated": False}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def run_task(url, instruction, workdir, mcp_servers=(), agent_timeout_sec=600, exec_timeout_sec=600,
                   cancel_after=None, close_after=None, wall_timeout=None, task_overrides=None):
    out = Outcome()
    os.makedirs(workdir, exist_ok=True)
    mcp_urls = [s["url"] for s in mcp_servers]
    task = {"type": "task", "protocol": 1, "session": os.urandom(8).hex(), "instruction": instruction, "workdir": workdir,
            "limits": {"agent_timeout_sec": agent_timeout_sec, "exec_timeout_sec": exec_timeout_sec, "max_output_bytes": MAX_OUTPUT, "max_write_bytes": MAX_WRITE},
            "mcp_servers": list(mcp_servers)}
    task.update(task_overrides or {})
    start = time.monotonic()
    deadline = start + (agent_timeout_sec or 10 ** 9)
    inflight = set()
    seen_ids = set()
    cancelled = asyncio.Event()

    async with websockets.connect(url, max_size=MAX_FRAME, ping_interval=None) as ws:
        await ws.send(json.dumps(task))
        sem = asyncio.Semaphore(MAX_INFLIGHT)

        async def reply(rid, payload):
            payload.update(type="result", id=rid)
            try:
                await ws.send(json.dumps(payload))
            except websockets.ConnectionClosed:
                pass

        async def execute(req):
            rid = req["id"]
            async with sem:
                inflight.add(rid)
                out.max_inflight = max(out.max_inflight, len(inflight))
                try:
                    if cancelled.is_set():
                        return await reply(rid, {"ok": False, "error": "cancelled: the time is up"})
                    kind = req["type"]
                    if kind == "exec":
                        left = max(1, int(deadline - time.monotonic() - 2))
                        t = max(1, min(int(req.get("timeout_sec") or 120), exec_timeout_sec, left))
                        res = await asyncio.get_running_loop().run_in_executor(None, run_exec, workdir, req["command"], t)
                        res["ok"] = True
                    elif kind == "read_file":
                        p = _resolve(workdir, req["path"])
                        if not os.path.isfile(p):
                            res = {"ok": False, "error": "no such file: %s" % req["path"]}
                        else:
                            data = open(p, "rb").read()
                            res = {"ok": True, "content_b64": base64.b64encode(data[:MAX_WRITE]).decode(), "size": len(data), "truncated": len(data) > MAX_WRITE}
                    elif kind == "write_file":
                        data = base64.b64decode(req["content_b64"])
                        p = _resolve(workdir, req["path"])
                        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                        with open(p, "ab" if req.get("append") else "wb") as f:
                            f.write(data)
                        res = {"ok": True, "size": os.path.getsize(p)}
                    elif kind == "http":
                        res = await asyncio.get_running_loop().run_in_executor(None, run_http, req, mcp_urls)
                    else:
                        res = {"ok": False, "error": "unknown"}
                    if cancelled.is_set():
                        res = {"ok": False, "error": "cancelled: the time is up"}
                    await reply(rid, res)
                finally:
                    inflight.discard(rid)

        async def canceller():
            when = cancel_after if cancel_after is not None else agent_timeout_sec
            if when is None:
                return
            await asyncio.sleep(when)
            cancelled.set()
            out.cancel_at = time.monotonic() - start
            try:
                await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
            except websockets.ConnectionClosed:
                pass

        async def closer():
            if close_after is None:
                return
            await asyncio.sleep(close_after)
            await ws.close()

        tasks = [asyncio.ensure_future(canceller()), asyncio.ensure_future(closer())]
        workers = []
        grace_end = None
        try:
            while True:
                timeout = None
                if cancelled.is_set():
                    grace_end = grace_end or time.monotonic() + 10
                    timeout = max(0.01, grace_end - time.monotonic())
                elif wall_timeout:
                    timeout = max(0.01, start + wall_timeout - time.monotonic())
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout)
                except asyncio.TimeoutError:
                    out.error = "no done within grace" if cancelled.is_set() else "wall timeout"
                    break
                except websockets.ConnectionClosed:
                    if out.final_message is None and out.error is None:
                        out.closed_without_done = True
                    break
                if out.done_at is not None:
                    out.frames_after_done += 1
                    continue
                try:
                    msg = json.loads(raw)
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    out.malformed += 1
                    continue
                kind = msg.get("type")
                if kind in ("exec", "read_file", "write_file", "http"):
                    rid = msg.get("id")
                    bad = not isinstance(rid, str) or not rid or len(rid) > 128
                    req_field = {"exec": "command", "read_file": "path", "write_file": "content_b64", "http": "url"}[kind]
                    if bad or msg.get(req_field) is None or (kind != "write_file" and not msg.get(req_field)):
                        out.malformed += 1
                        if not bad:
                            await reply(rid, {"ok": False, "error": "malformed"})
                        continue
                    if kind == "write_file" and len(msg["content_b64"]) * 3 // 4 > MAX_WRITE:
                        out.malformed += 1
                        await reply(rid, {"ok": False, "error": "write over 10 MB"})
                        continue
                    if rid in seen_ids and rid in inflight:
                        out.duplicate_ids.append(rid)
                    seen_ids.add(rid)
                    out.requests.append({"type": kind, "id": rid, "t": time.monotonic() - start, **({"command": msg.get("command")[:300]} if kind == "exec" else {"path": msg.get("path")} if "path" in msg else {})})
                    workers.append(asyncio.ensure_future(execute(msg)))
                elif kind == "log":
                    out.logs.append(msg.get("text") or "")
                elif kind == "usage":
                    ok = all(isinstance(msg.get(k, 0) or 0, int) and 0 <= (msg.get(k) or 0) < 2 ** 53 for k in ("input_tokens", "output_tokens", "cache_read_tokens"))
                    if not ok or not (msg.get("model") is None or isinstance(msg.get("model"), str)):
                        out.malformed += 1
                    out.usage.append(msg)
                elif kind == "done":
                    out.final_message = msg.get("final_message")
                    out.done_at = time.monotonic() - start
                    break
                elif kind == "error":
                    out.error = msg.get("message")
                    break
                else:
                    out.malformed += 1
                if out.malformed > 20:
                    out.error = "too many malformed frames"
                    break
        finally:
            for t in tasks + workers:
                t.cancel()
            await asyncio.gather(*tasks, *workers, return_exceptions=True)
    return out
