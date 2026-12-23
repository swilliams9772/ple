"""Deterministic OpenAI-compatible chat-completions server (TEST DOUBLE).

Never used to produce competition artifacts or scores. It exists to exercise
the harness's transport, retry, streaming, tool-calling and phase logic over
real TCP, with fault injection.

Responses come from a policy: policy(request_body, state) -> Reply
  Reply(content=str|None, tool_calls=[(name, args_dict)], finish="stop"|"length", extra=...)
Faults (queued, consumed one per request): "429", "500", "503", "400_context",
"400_param:<name>", "400_tokens:<n>", "malformed", "cut", "no_choices",
"empty", "slow:<sec>", "hang".
"""

import asyncio
import itertools
import json
import os
import re
import sys
import time

_ids = itertools.count(1)


class Reply(object):
    def __init__(self, content=None, tool_calls=None, finish=None, reasoning=None, signature=None, usage=None):
        self.content = content
        self.tool_calls = tool_calls or []
        self.finish = finish or ("tool_calls" if self.tool_calls else "stop")
        self.reasoning = reasoning
        self.signature = signature
        self.usage = usage or {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 200}}


class MockLLM(object):
    def __init__(self, policy, flavor="openai", log_path=None):
        self.policy = policy
        self.flavor = flavor  # openai | gemini (thought signatures) | claude (thinking blocks)
        self.faults = []
        self.requests = []
        self.state = {}
        self.server = None
        self.port = None
        self.log_path = log_path
        self.signature_violations = []
        self.issued_signatures = {}

    # ------------------------------------------------------------- server
    async def start(self, host="127.0.0.1", port=0):
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    @property
    def base_url(self):
        return "http://127.0.0.1:%d/v1" % self.port

    async def _conn(self, reader, writer):
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, path, _ = lines[0].split(" ", 2)
                headers = {}
                for l in lines[1:]:
                    if ":" in l:
                        k, v = l.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                n = int(headers.get("content-length") or 0)
                body = await reader.readexactly(n) if n else b""
                keep = await self._handle(method, path, headers, body, writer)
                if not keep:
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _send(self, writer, status, payload, ctype="application/json", extra=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        hdr = "HTTP/1.1 %d X\r\nContent-Type: %s\r\nContent-Length: %d\r\n%s\r\n" % (status, ctype, len(data), "".join("%s: %s\r\n" % kv for kv in (extra or {}).items()))
        writer.write(hdr.encode() + data)
        await writer.drain()
        return True

    async def _handle(self, method, path, headers, body, writer):
        if method == "GET" and path.rstrip("/").endswith("/models"):
            return await self._send(writer, 200, {"data": [{"id": "mock"}]})
        if method != "POST" or not path.rstrip("/").endswith("/chat/completions"):
            return await self._send(writer, 404, {"error": {"message": "not found"}})
        try:
            req = json.loads(body)
        except ValueError:
            return await self._send(writer, 400, {"error": {"message": "invalid json body"}})
        self.requests.append({"t": time.time(), "body": req, "auth": headers.get("authorization")})
        if self.log_path:
            with open(self.log_path, "a") as f:
                rec = {"t": time.time(), "n_messages": len(req.get("messages") or []), "stream": req.get("stream"), "keys": sorted(req)}
                if os.environ.get("MOCK_LLM_LOG_MESSAGES") == "1":
                    rec["tools"] = [t.get("function", {}).get("name") for t in req.get("tools") or []]
                    rec["messages"] = req.get("messages")
                f.write(json.dumps(rec) + "\n")
        self._check_signatures(req)
        fault = self.faults.pop(0) if self.faults else None
        if fault:
            r = await self._fault(fault, req, writer)
            if r is not None:
                return r
        if req.get("messages") and "Reply with the word OK." in json.dumps(req["messages"][-1]):
            reply = Reply("OK")
        else:
            reply = self.policy(req, self.state)
        if req.get("stream"):
            return await self._stream(writer, req, reply)
        return await self._send(writer, 200, self._completion(req, reply))

    async def _fault(self, fault, req, writer):
        if fault in ("429", "500", "503", "502"):
            return await self._send(writer, int(fault), {"error": {"message": "injected %s" % fault}}, extra={"Retry-After": "0"})
        if fault == "400_context":
            return await self._send(writer, 400, {"error": {"message": "This model's maximum context length is 1000 tokens. However, your messages resulted in 5000 tokens.", "code": "context_length_exceeded"}})
        if fault.startswith("400_param:"):
            name = fault.split(":", 1)[1]
            if name in req:
                return await self._send(writer, 400, {"error": {"message": "Unsupported parameter: '%s' is not supported with this model." % name}})
            return None
        if fault.startswith("400_tokens:"):
            limit = int(fault.split(":", 1)[1])
            key = "max_completion_tokens" if "max_completion_tokens" in req else "max_tokens"
            if int(req.get(key) or 0) > limit:
                return await self._send(writer, 400, {"error": {"message": "max_tokens: %d > %d, which is the maximum allowed number of output tokens" % (req.get(key), limit)}})
            return None
        if fault == "malformed":
            return await self._send(writer, 200, b"{not json", "application/json")
        if fault == "no_choices":
            return await self._send(writer, 200, {"id": "x", "choices": []})
        if fault == "empty":
            reply = Reply("")
            return await (self._stream(writer, req, reply) if req.get("stream") else self._send(writer, 200, self._completion(req, reply)))
        if fault == "cut":
            if req.get("stream"):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                chunk = b'data: {"id":"c","choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n'
                writer.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                await writer.drain()
                writer.close()
                return False
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{\"id\":")
            await writer.drain()
            writer.close()
            return False
        if fault.startswith("slow:"):
            await asyncio.sleep(float(fault.split(":")[1]))
            return None
        if fault == "hang":
            await asyncio.sleep(3600)
            return False
        raise ValueError("unknown fault " + fault)

    # ------------------------------------------------------------- payloads
    def _tool_call_objs(self, reply):
        out = []
        for name, args in reply.tool_calls:
            cid = "call_%d" % next(_ids)
            tc = {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args) if not isinstance(args, str) else args}}
            if self.flavor == "gemini":
                sig = "sig-%s" % cid
                tc["extra_content"] = {"google": {"thought_signature": sig}}
                self.issued_signatures[cid] = sig
            out.append(tc)
        return out

    def _message(self, reply):
        msg = {"role": "assistant", "content": reply.content}
        if reply.tool_calls:
            msg["tool_calls"] = self._tool_call_objs(reply)
        if self.flavor == "claude":
            msg["reasoning_content"] = reply.reasoning or "thinking..."
            msg["thinking_blocks"] = [{"type": "thinking", "thinking": reply.reasoning or "thinking...", "signature": "claude-sig-%d" % next(_ids)}]
        return msg

    def _completion(self, req, reply):
        return {"id": "cmpl-%d" % next(_ids), "object": "chat.completion", "created": int(time.time()), "model": req.get("model"),
                "choices": [{"index": 0, "message": self._message(reply), "finish_reason": reply.finish}], "usage": reply.usage}

    async def _stream(self, writer, req, reply):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
        cid = "cmpl-%d" % next(_ids)

        async def emit(obj):
            data = b"data: " + (obj if isinstance(obj, bytes) else json.dumps(obj).encode()) + b"\n\n"
            writer.write(b"%x\r\n%s\r\n" % (len(data), data))
            await writer.drain()

        msg = self._message(reply)
        await emit({"id": cid, "choices": [{"index": 0, "delta": {"role": "assistant"}}]})
        writer.write(b"%x\r\n%s\r\n" % (len(b": keepalive\n\n"), b": keepalive\n\n"))
        if msg.get("reasoning_content"):
            await emit({"id": cid, "choices": [{"index": 0, "delta": {"reasoning_content": msg["reasoning_content"]}}]})
        if msg.get("thinking_blocks"):
            await emit({"id": cid, "choices": [{"index": 0, "delta": {"thinking_blocks": msg["thinking_blocks"]}}]})
        content = msg.get("content") or ""
        step = max(7, len(content) // 20)
        for i in range(0, len(content), step):
            await emit({"id": cid, "choices": [{"index": 0, "delta": {"content": content[i:i + step]}}]})
        for k, tc in enumerate(msg.get("tool_calls") or []):
            args = tc["function"]["arguments"]
            first = {"index": k, "id": tc["id"], "type": "function", "function": {"name": tc["function"]["name"], "arguments": ""}}
            if tc.get("extra_content"):
                first["extra_content"] = tc["extra_content"]
            await emit({"id": cid, "choices": [{"index": 0, "delta": {"tool_calls": [first]}}]})
            step = max(11, len(args) // 20)
            for i in range(0, len(args), step):
                await emit({"id": cid, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": k, "function": {"arguments": args[i:i + step]}}]}}]})
        await emit({"id": cid, "choices": [{"index": 0, "delta": {}, "finish_reason": reply.finish}]})
        await emit({"id": cid, "choices": [], "usage": reply.usage})
        await emit(b"[DONE]")
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        return True

    def _check_signatures(self, req):
        if self.flavor != "gemini":
            return
        for m in req.get("messages") or []:
            for tc in m.get("tool_calls") or []:
                want = self.issued_signatures.get(tc.get("id"))
                got = ((tc.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                if want and got != want:
                    self.signature_violations.append(tc.get("id"))


# --------------------------------------------------------------------- policies

def task_text(req):
    """The task instruction from the harness's WORK/VERIFY user message."""
    for m in req.get("messages") or []:
        c = m.get("content")
        if m.get("role") == "user" and isinstance(c, str) and "TASK (verbatim):" in c:
            return c.split("TASK (verbatim):", 1)[1]
    return ""


def system_text(req):
    m = (req.get("messages") or [{}])[0]
    return m.get("content") if m.get("role") == "system" and isinstance(m.get("content"), str) else ""


def calls_made(req):
    out = []
    for m in req.get("messages") or []:
        for tc in m.get("tool_calls") or []:
            out.append(tc["function"]["name"])
    return out


def last_tool_results(req):
    res = []
    for m in reversed(req.get("messages") or []):
        if m.get("role") == "tool":
            res.append(m.get("content") or "")
        elif m.get("role") == "assistant":
            break
    return list(reversed(res))


def all_tool_results(req):
    return [m.get("content") or "" for m in req.get("messages") or [] if m.get("role") == "tool"]


def kit_policy(req, state):
    """Follows simple file/MCP instructions such as the official kit's smoke and
    MCP checks, through the harness's own tools. Generic: parses the instruction
    text, never a task id."""
    sys_t = system_text(req)
    last = (req.get("messages") or [{}])[-1].get("content")
    last = last if isinstance(last, str) else ""
    if sys_t.startswith("You are an independent checking engineer"):
        return Reply('{"verdict":"pass","defects":[],"checked":["file content matches instruction"]}')
    if "Context is being condensed" in last:
        return Reply("Handoff: task as stated; deliverable written and validated.")
    if "Time is nearly up" in last:
        return Reply("Final: the requested file was written in the workdir.")
    task = task_text(req)
    made = calls_made(req)
    m_file = re.search(r"file named `([^`]+)`.*?\(`([^`]+)`\)", task, re.S)
    if not m_file:
        return slow_policy(5)(req, state)
    path = (m_file.group(2).rstrip("/") + "/" + m_file.group(1)) if m_file else "/tmp/out.txt"
    m_line = re.search(r"single line:\s*\n\s*\n(.+?)\n", task)
    m_tool = re.search(r"MCP server `([^`]+)` has a tool named `([^`]+)`", task)
    if "register" not in made:
        return Reply("Registering the contract.", [("register", {"deliverables": [path], "requirements": ["File %s with exactly the requested content" % path]})])
    content = None
    if m_tool:
        server, tool = m_tool.group(1), m_tool.group(2)
        direct = "mcp_%s__%s" % (server, tool)
        tool_names = [t["function"]["name"] for t in req.get("tools") or []]
        if not any(n in (direct, "mcp_call") for n in made):
            if direct in tool_names:
                return Reply(None, [(direct, {})])
            return Reply(None, [("mcp_call", {"server": server, "tool": tool, "arguments": {}})])
        for r in all_tool_results(req):
            mm = re.search(r"\b(MCP-[0-9A-F]{8}|[A-Z]+-[0-9A-F]{6,})\b", r)
            if mm:
                content = mm.group(1)
        content = content or "UNKNOWN"
    elif m_line:
        content = m_line.group(1).strip()
    if "write_file" not in made:
        return Reply(None, [("write_file", {"path": path, "content": (content or "ok") + "\n"})])
    if "validate" not in made:
        return Reply(None, [("validate", {"path": path})])
    if "track" not in made:
        return Reply(None, [("track", {"id": 1, "status": "met", "evidence": "validated"})])
    return Reply("done")


def slow_policy(delay_sec):
    """Keeps working (one exec per turn) forever; used for cancel/deadline tests."""
    def policy(req, state):
        sys_t = system_text(req)
        if sys_t.startswith("You are an independent checking engineer"):
            return Reply('{"verdict":"pass","defects":[]}')
        made = calls_made(req)
        if "register" not in made:
            return Reply(None, [("register", {"deliverables": ["/tmp/never.txt"], "requirements": ["long work"]})])
        return Reply(None, [("exec", {"command": "sleep %s; echo step %d" % (delay_sec, len(made)), "timeout_sec": 600})])
    return policy


def env_probe_policy(req, state):
    """Environment compatibility probe for real task containers: lists the MCP
    tool catalog, checks the toolkit, then stops. Solves nothing; never reads
    task ids or graders."""
    sys_t = system_text(req)
    if sys_t.startswith("You are an independent checking engineer"):
        return Reply('{"verdict":"pass","defects":[]}')
    last = (req.get("messages") or [{}])[-1].get("content")
    if isinstance(last, str) and ("Time is nearly up" in last or "Context is being condensed" in last):
        return Reply("Environment probe finished; no deliverables were attempted.")
    made = calls_made(req)
    names = [t["function"]["name"] for t in req.get("tools") or []]
    if "mcp_find" in names and "mcp_find" not in made:
        return Reply(None, [("mcp_find", {"query": ""})])
    if "exec" not in made:
        return Reply(None, [("exec", {"command": "python3 /tmp/vt/vt.py help 2>&1 | head -3; echo VT_EXIT=$?; ls -la | head -30", "timeout_sec": 60})])
    return Reply("Environment probe finished; no deliverables were attempted.")


POLICIES = {"kit": kit_policy, "envprobe": env_probe_policy}


async def _main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("MOCK_LLM_PORT", "18431"))
    host = os.environ.get("MOCK_LLM_HOST", "0.0.0.0")
    m = MockLLM(POLICIES[os.environ.get("MOCK_LLM_POLICY", "kit")], flavor=os.environ.get("MOCK_LLM_FLAVOR", "openai"), log_path=os.environ.get("MOCK_LLM_LOG"))
    await m.start(host, port)
    print("mock llm listening on %s:%d (flavor %s)" % (host, m.port, m.flavor), flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
