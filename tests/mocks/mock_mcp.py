"""Streamable-HTTP MCP server (TEST DOUBLE) with sessions, expiry, paging,
SSE/JSON replies, batches, many tools and image results."""

import asyncio
import base64
import json
import secrets


TINY_PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5"
    "dd0c8b0000000049454e44ae426082")).decode()


class MockMCP(object):
    def __init__(self, n_tools=3, page_size=0, sse=True, expire_after=0, big_schema=False):
        self.n_tools = n_tools
        self.page_size = page_size
        self.sse = sse
        self.expire_after = expire_after
        self.big_schema = big_schema
        self.sessions = {}
        self.calls = []
        self.state = {"cells": {}}
        self.word = "MCP-" + secrets.token_hex(4).upper()
        self.server = None
        self.port = None
        self.requests = 0

    def tools(self):
        base = [
            {"name": "secret_word", "description": "Returns the secret word.", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "set_cell", "description": "Set a spreadsheet cell value in the open workbook.",
             "inputSchema": {"type": "object", "properties": {"cell": {"type": "string", "title": "Cell"}, "value": {"anyOf": [{"type": "number"}, {"type": "string"}, {"type": "null"}], "default": None}},
                             "required": ["cell", "value"], "$defs": {"unused": {"type": "string"}}}},
            {"name": "get_cell", "description": "Read a cell value.", "inputSchema": {"type": "object", "properties": {"cell": {"$ref": "#/$defs/CellRef"}}, "required": ["cell"], "$defs": {"CellRef": {"type": "string"}}}},
            {"name": "snapshot", "description": "Screenshot of the application window.", "inputSchema": {"type": "object", "properties": {}}},
        ]
        extra = []
        for i in range(max(0, self.n_tools - len(base))):
            props = {"p%d" % k: {"type": "string", "description": "parameter %d " % k + ("x" * 400 if self.big_schema else "")} for k in range(8)}
            extra.append({"name": "tool_%03d" % i, "description": "Synthetic tool number %d for catalog-size tests." % i, "inputSchema": {"type": "object", "properties": props}})
        return base + extra

    async def start(self, host="127.0.0.1", port=0):
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    @property
    def url(self):
        return "http://127.0.0.1:%d/mcp/" % self.port

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    def answer(self, msg, session):
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "mock", "version": "1"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            tools = self.tools()
            if self.page_size:
                start = int(params.get("cursor") or 0)
                page = tools[start:start + self.page_size]
                res = {"tools": page}
                if start + self.page_size < len(tools):
                    res["nextCursor"] = str(start + self.page_size)
                return res
            return {"tools": tools}
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            self.calls.append((name, args))
            if name == "secret_word":
                return {"content": [{"type": "text", "text": self.word}], "isError": False}
            if name == "set_cell":
                self.state["cells"][args.get("cell")] = args.get("value")
                return {"content": [{"type": "text", "text": "ok"}], "isError": False}
            if name == "get_cell":
                return {"content": [{"type": "text", "text": json.dumps({"cell": args.get("cell"), "value": self.state["cells"].get(args.get("cell"))})}], "structuredContent": {"value": self.state["cells"].get(args.get("cell"))}, "isError": False}
            if name == "snapshot":
                return {"content": [{"type": "text", "text": "window"}, {"type": "image", "data": TINY_PNG, "mimeType": "image/png"}], "isError": False}
            if name and name.startswith("tool_"):
                return {"content": [{"type": "text", "text": "called %s" % name}], "isError": False}
            return {"content": [{"type": "text", "text": "unknown tool %s" % name}], "isError": True}
        return None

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
                status, out_headers, data = self.handle(method, headers, body)
                hdr = "HTTP/1.1 %d X\r\nContent-Length: %d\r\n%s\r\n" % (status, len(data), "".join("%s: %s\r\n" % kv for kv in out_headers.items()))
                writer.write(hdr.encode() + data)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()

    def handle(self, method, headers, body):
        self.requests += 1
        if method == "DELETE":
            self.sessions.pop(headers.get("mcp-session-id"), None)
            return 200, {}, b""
        if method != "POST":
            return 405, {}, b""
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            return 400, {"Content-Type": "application/json"}, b'{"error":"bad json"}'
        batch = msg if isinstance(msg, list) else [msg]
        sid = headers.get("mcp-session-id")
        is_init = any(isinstance(m, dict) and m.get("method") == "initialize" for m in batch)
        if is_init:
            sid = secrets.token_hex(8)
            self.sessions[sid] = 0
        elif sid not in self.sessions:
            return 404, {"Content-Type": "application/json"}, b'{"jsonrpc":"2.0","error":{"code":-32001,"message":"Session not found"}}'
        else:
            self.sessions[sid] += 1
            if self.expire_after and self.sessions[sid] > self.expire_after:
                del self.sessions[sid]
                return 404, {"Content-Type": "application/json"}, b'{"jsonrpc":"2.0","error":{"code":-32001,"message":"Session expired"}}'
            if not is_init and headers.get("mcp-protocol-version") is None:
                return 400, {}, b'{"error":"missing MCP-Protocol-Version"}'
        answers = []
        for m in batch:
            if isinstance(m, dict) and "id" in m:
                r = self.answer(m, sid)
                answers.append({"jsonrpc": "2.0", "id": m["id"], **({"result": r} if r is not None else {"error": {"code": -32601, "message": "unknown method"}})})
        hdrs = {"Mcp-Session-Id": sid}
        if not answers:
            return 202, hdrs, b""
        data = answers if isinstance(msg, list) else answers[0]
        if self.sse:
            hdrs["Content-Type"] = "text/event-stream"
            return 200, hdrs, b": ping\n\nevent: message\ndata: " + json.dumps(data).encode() + b"\n\n"
        hdrs["Content-Type"] = "application/json"
        return 200, hdrs, json.dumps(data).encode()
