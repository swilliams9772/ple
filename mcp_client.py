"""Streamable-HTTP MCP client that runs through the bridge's `http` request."""

import json
import re

from bridge import b64, dump, unb64

PROTOCOL = "2025-06-18"
NAME_RE = re.compile(r"[^A-Za-z0-9_]")
DROP_KEYS = {"$schema", "$id", "title", "examples", "default", "$comment", "readOnly", "writeOnly", "deprecated"}


class MCPError(Exception):
    pass


def parse_body(text, rid):
    """Return the JSON-RPC response with id `rid` from JSON or SSE text."""
    blocks = []
    try:
        blocks.append(json.loads(text))
    except ValueError:
        for event in text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(l[5:].lstrip() for l in event.splitlines() if l.startswith("data:"))
            if data and data != "[DONE]":
                try:
                    blocks.append(json.loads(data))
                except ValueError:
                    continue
    flat = []
    for b in blocks:
        flat.extend(b if isinstance(b, list) else [b])
    for b in flat:
        if isinstance(b, dict) and b.get("id") == rid:
            if b.get("error") is not None:
                raise MCPError(dump(b["error"])[:1500])
            return b.get("result") or {}
    raise MCPError("no JSON-RPC reply with the request id; check application state before repeating")


def sanitize_schema(schema, depth=0, defs=None):
    """Make a JSON schema acceptable to strict function-calling providers."""
    if depth > 12 or not isinstance(schema, dict):
        return {"type": "string"} if depth > 12 else schema
    if defs is None:
        defs = dict(schema.get("$defs") or schema.get("definitions") or {})
    if "$ref" in schema:
        ref = str(schema["$ref"]).split("/")[-1]
        target = defs.get(ref)
        return sanitize_schema(target, depth + 1, defs) if isinstance(target, dict) else {"type": "object"}
    out = {}
    for k, v in schema.items():
        if k in DROP_KEYS or k in ("$defs", "definitions"):
            continue
        if k == "type" and isinstance(v, list):
            kinds = [t for t in v if t != "null"]
            out["type"] = kinds[0] if kinds else "string"
        elif k in ("anyOf", "oneOf"):
            options = [o for o in v if isinstance(o, dict) and o.get("type") != "null"]
            if len(options) == 1:
                out.update(sanitize_schema(options[0], depth + 1, defs))
            elif options:
                out[k] = [sanitize_schema(o, depth + 1, defs) for o in options]
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: sanitize_schema(pv, depth + 1, defs) for pk, pv in v.items()}
        elif k == "items":
            out[k] = sanitize_schema(v, depth + 1, defs)
        elif k == "allOf" and isinstance(v, list):
            for part in v:
                merged = sanitize_schema(part, depth + 1, defs)
                if isinstance(merged, dict):
                    for mk, mv in merged.items():
                        if mk == "properties":
                            out.setdefault("properties", {}).update(mv)
                        elif mk == "required":
                            out["required"] = sorted(set(out.get("required", [])) | set(mv))
                        else:
                            out.setdefault(mk, mv)
        else:
            out[k] = v
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    if out.get("type") == "array" and "items" not in out:
        out["items"] = {"type": "string"}
    if "required" in out and isinstance(out.get("properties"), dict):
        out["required"] = [r for r in out["required"] if r in out["properties"]]
    return out


class Session:
    def __init__(self, bridge, server):
        self.bridge = bridge
        self.name = server.get("name") or "mcp"
        self.url = server["url"]
        self.seq = 0
        self.session_id = None
        self.version = None
        self.ready = False
        self.tools = None
        self.mutations = 0
        self.reads = 0

    def headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.version:
            h["MCP-Protocol-Version"] = self.version
        return h

    async def rpc(self, method, params=None, notify=False, timeout=120):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        rid = None
        if not notify:
            self.seq += 1
            rid = self.seq
            msg["id"] = rid
        r = await self.bridge.http(self.url, "POST", self.headers(), dump(msg).encode(), timeout)
        status = r.get("status") or 0
        for k, v in (r.get("headers") or {}).items():
            if k.lower() == "mcp-session-id" and v:
                self.session_id = v
        if not r.get("ok", True) and not status:
            raise MCPError("MCP transport failed: " + str(r.get("error"))[:500])
        if status == 404 and self.session_id:
            self.ready = False
            self.session_id = None
            raise MCPError("session expired")
        if notify:
            return None
        if not 200 <= status < 300:
            raise MCPError("MCP HTTP %s: %s" % (status, unb64(r.get("body_b64")).decode("utf-8", "replace")[:500]))
        if r.get("truncated"):
            raise MCPError("MCP reply truncated at 10 MB; request a smaller result")
        return parse_body(unb64(r.get("body_b64")).decode("utf-8", "replace"), rid)

    async def initialize(self):
        self.session_id = None
        self.version = None
        result = await self.rpc(
            "initialize",
            {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "veritas", "version": "3"}},
        )
        self.version = result.get("protocolVersion") or PROTOCOL
        await self.rpc("notifications/initialized", {}, notify=True)
        self.ready = True

    async def call(self, method, params, timeout=120):
        if not self.ready:
            await self.initialize()
        try:
            return await self.rpc(method, params, timeout=timeout)
        except MCPError as e:
            if "session expired" not in str(e):
                raise
            await self.initialize()
            return await self.rpc(method, params, timeout=timeout)

    async def list_tools(self):
        if self.tools is not None:
            return self.tools
        tools, cursor, pages = [], None, 0
        while pages < 50:
            result = await self.call("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict) and t.get("name"))
            cursor = result.get("nextCursor")
            pages += 1
            if not cursor:
                break
        self.tools = tools
        return tools

    async def call_tool(self, name, arguments, timeout=300):
        result = await self.call("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if not result.get("isError"):
            self.mutations += 1
        return result


def render_result(result, limit=30000):
    """Return (text, [data-url images]) from an MCP tools/call result."""
    parts, images = [], []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "image" and item.get("data"):
            mime = item.get("mimeType") or "image/png"
            if len(item["data"]) < 4_000_000:
                images.append("data:%s;base64,%s" % (mime, item["data"]))
                parts.append("[image %d attached]" % len(images))
        elif kind == "resource":
            res = item.get("resource") or {}
            parts.append(str(res.get("text") or dump(res))[:limit])
        else:
            parts.append(dump(item)[:2000])
    if not parts and result.get("structuredContent") is not None:
        parts.append(dump(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    if result.get("isError"):
        text = "TOOL ERROR: " + text
    return text, images


def function_name(server, tool, taken):
    base = "mcp_" + NAME_RE.sub("_", server)[:16] + "__" + NAME_RE.sub("_", tool)
    base = base[:60]
    name, n = base, 2
    while name in taken:
        name = base[:56] + "_" + str(n)
        n += 1
    taken.add(name)
    return name
