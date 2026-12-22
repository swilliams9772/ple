"""OpenAI Chat Completions client for every google-cloud model, streamed.

Retries 408/409/429/5xx, transport errors, cut or malformed streams with
backoff inside the caller's deadline. A 400 is never retried unchanged: an
unsupported parameter is dropped once, a context overflow raises
ContextOverflow so the agent can compact, anything else raises BadRequest.
Partial replies are discarded, so the conversation never holds a cut turn.
"""

import asyncio
import json
import os
import re
import time

import httpx

RETRY_WAITS = (4, 12, 30, 60, 120, 120)
RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many tokens"
    r"|prompt is too long|maximum prompt length|input token count"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support"
    r"|not (allowed|permitted)|extra (inputs|fields)|unexpected|invalid",
    re.I,
)
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {"role", "content", "tool_calls", "function_call", "refusal", "reasoning_content", "reasoning"}
OPTIONAL_PARAMS = ("stream_options", "reasoning_effort", "parallel_tool_calls", "max_completion_tokens", "max_tokens")


class BadRequest(Exception):
    pass


class ContextOverflow(BadRequest):
    pass


class OutOfTime(Exception):
    pass


class Transient(Exception):
    def __init__(self, message, after=None):
        super().__init__(message)
        self.after = after


RETRY_IN = re.compile(r"retry in\s+(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:(\d+(?:\.\d+)?)s)?", re.I)
RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')
PER_DAY = re.compile(r"per ?day|PerDay", re.I)


def retry_hint(text):
    """Seconds the provider asks us to wait, or None. A per-day quota with no
    hint is treated as unrecoverable within a task."""
    m = RETRY_DELAY.search(text or "")
    if m:
        return float(m.group(1))
    m = RETRY_IN.search(text or "")
    if m and any(m.groups()):
        h, mi, s = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)
    if PER_DAY.search(text or ""):
        return float("inf")
    return None


def family(model):
    m = (model or "").lower()
    for name in ("claude", "gemini", "gemma", "gpt-oss", "glm", "llama"):
        if name in m:
            return name
    return "other"


# Conservative prompt windows (tokens). Unknown models use the smallest.
WINDOWS = {
    "gemini": 1_000_000,
    "claude": 200_000,
    "gemma": 120_000,
    "gpt-oss": 128_000,
    "glm": 128_000,
    "llama": 128_000,
    "other": 128_000,
}


def merged(old, new, key=""):
    if key == "thinking_blocks" and isinstance(new, list):
        out = [dict(b) for b in (old or [])]
        for b in new:
            if not isinstance(b, dict):
                continue
            last = out[-1] if out else None
            if (
                last is None
                or last.get("signature")
                or last.get("data")
                or b.get("data")
                or last.get("type") != b.get("type")
            ):
                out.append(dict(b))
                continue
            last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
            if b.get("signature"):
                last["signature"] = b["signature"]
        return out
    if isinstance(old, dict) and isinstance(new, dict):
        return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
    if isinstance(old, str) and isinstance(new, str) and key in ("thought_signature", "signature"):
        return new or old
    if isinstance(old, list) and isinstance(new, list):
        return old + new
    return new if new is not None else old


def extras(part, known):
    return {k: v for k, v in (part or {}).items() if k not in known and v is not None}


class Reply:
    """Accumulates streamed deltas (or one non-streamed message)."""

    def __init__(self):
        self.text = ""
        self.reasoning = ""
        self.calls = {}
        self.order = []
        self.extra = {}
        self.finish = None
        self.usage = None
        self._last = None

    def add_call(self, part):
        index = part.get("index")
        cid = part.get("id") or ""
        fn = part.get("function") or {}
        name = fn.get("name") or ""
        key = ("i", index) if index is not None else None
        if key is not None and key in self.calls and cid and self.calls[key]["id"] not in ("", cid):
            key = ("id", cid)
        if key is None:
            if cid:
                key = ("id", cid)
            elif self._last is not None and not (name and self.calls[self._last]["name"]):
                key = self._last
            else:
                key = ("n", len(self.calls))
        if key not in self.calls:
            self.calls[key] = {"id": "", "name": "", "arguments": "", "extra": {}, "fextra": {}}
            self.order.append(key)
        c = self.calls[key]
        c["id"] = c["id"] or cid
        c["name"] = c["name"] or name
        args = fn.get("arguments")
        if isinstance(args, dict):
            args = json.dumps(args)
        c["arguments"] += args or ""
        c["extra"] = merged(c["extra"], extras(part, CALL_FIELDS))
        c["fextra"] = merged(c["fextra"], extras(fn, FUNCTION_FIELDS))
        self._last = key

    def add_delta(self, delta):
        if delta.get("content"):
            self.text += delta["content"]
        for k in ("reasoning_content", "reasoning"):
            if isinstance(delta.get(k), str):
                self.reasoning += delta[k]
        for part in delta.get("tool_calls") or []:
            if isinstance(part, dict):
                self.add_call(part)
        self.extra = merged(self.extra, extras(delta, DELTA_FIELDS))

    def tool_calls(self):
        out = []
        seen = set()
        for n, key in enumerate(self.order):
            c = self.calls[key]
            if not c["name"]:
                continue
            cid = c["id"] or "call_%d_%d" % (int(time.time() * 1000) % 10**8, n)
            while cid in seen:
                cid += "_"
            seen.add(cid)
            out.append(
                {
                    **c["extra"],
                    "id": cid,
                    "type": "function",
                    "function": {**c["fextra"], "name": c["name"], "arguments": c["arguments"] or "{}"},
                }
            )
        return out

    def message(self):
        msg = {**self.extra, "role": "assistant", "content": self.text or None}
        calls = self.tool_calls()
        if calls:
            msg["tool_calls"] = calls
        if self.reasoning and "reasoning_content" not in msg:
            msg["reasoning_content"] = self.reasoning
        for holder in (msg, msg.get("provider_specific_fields") or {}):
            blocks = holder.get("thinking_blocks") if isinstance(holder, dict) else None
            if isinstance(blocks, list):
                holder["thinking_blocks"] = [
                    b for b in blocks if isinstance(b, dict) and (b.get("signature") or b.get("data"))
                ]
        return msg


def mark_cache(messages):
    """Claude needs explicit cache breakpoints: system prompt and newest message."""
    out = list(messages)
    for i in sorted({0, len(out) - 1}):
        m = out[i]
        c = m.get("content")
        if isinstance(c, str) and c:
            out[i] = {**m, "content": [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]}
        elif isinstance(c, list) and c:
            parts = [dict(p) for p in c]
            parts[-1]["cache_control"] = {"type": "ephemeral"}
            out[i] = {**m, "content": parts}
    return out


class Model:
    def __init__(self, env=None, transport=None, sleep=asyncio.sleep, clock=time.monotonic):
        env = env if env is not None else os.environ
        self.name = env.get("MODEL_NAME") or ""
        base = (env.get("MODEL_BASE_URL") or env.get("OPENAI_BASE_URL") or "").rstrip("/")
        self.url = base + "/chat/completions"
        key = env.get("MODEL_API_KEY") or env.get("OPENAI_API_KEY") or "none"
        self.family = family(self.name)
        self.max_output = int(env.get("VERITAS_MAX_OUTPUT") or 32000)
        self.effort = env.get("VERITAS_EFFORT") or ""
        self.stream = (env.get("VERITAS_STREAM") or "1") != "0"
        self.retry_scale = float(env.get("VERITAS_RETRY_SCALE") or 1.0)
        self.window = int(env.get("VERITAS_CONTEXT_TOKENS") or WINDOWS[self.family])
        self.dropped = set()
        self.token_param = "max_tokens"
        self.sleep = sleep
        self.clock = clock
        self.client = httpx.AsyncClient(
            headers={"Authorization": "Bearer " + key},
            timeout=httpx.Timeout(connect=30, read=1500, write=120, pool=60),
            transport=transport,
        )
        self.calls = 0
        self.retries = 0
        self.failures = []

    async def close(self):
        await self.client.aclose()

    def body(self, messages, tools):
        body = {"model": self.name, "messages": mark_cache(messages) if self.family == "claude" else messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        body[self.token_param] = self.max_output
        if self.effort:
            body["reasoning_effort"] = self.effort
        if self.stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        for k in self.dropped:
            body.pop(k, None)
        return body

    def adapt(self, text):
        """Change the request after a 400 that names a parameter. True if changed."""
        low = text.lower()
        if "tokens" in low and ("max" in low or "limit" in low):
            limits = [int(n) for n in re.findall(r"\b(\d{3,7})\b", text) if 1024 <= int(n) < self.max_output]
            if limits:
                self.max_output = min(limits)
                return True
        if not UNSUPPORTED.search(text):
            return False
        for param in OPTIONAL_PARAMS:
            if param in low and param not in self.dropped:
                if param == "max_tokens" and self.token_param == "max_tokens":
                    self.token_param = "max_completion_tokens"
                    return True
                if param == "max_completion_tokens":
                    self.token_param = "max_tokens"
                    self.dropped.add("max_completion_tokens")
                    return True
                self.dropped.add(param)
                return True
        if "stream" in low and self.stream:
            self.stream = False
            return True
        return False

    async def complete(self, messages, tools, deadline):
        """Return (message dict, finish_reason, usage dict). Raises on failure."""
        attempt = 0
        adapted = 0
        while True:
            left = deadline - self.clock()
            if left < 5:
                raise OutOfTime("no time for a model call")
            self.calls += 1
            try:
                return await asyncio.wait_for(self._once(messages, tools), left)
            except asyncio.TimeoutError:
                raise OutOfTime("model call cut at deadline")
            except BadRequest as e:
                text = str(e)
                if CONTEXT_FULL.search(text) or text.startswith("HTTP 413"):
                    raise ContextOverflow(text) from None
                if adapted < 4 and self.adapt(text):
                    adapted += 1
                    continue
                self.failures.append("400 " + text[:200])
                raise
            except (Transient, httpx.TransportError, ValueError, KeyError, IndexError, TypeError) as e:
                self.failures.append(type(e).__name__ + " " + str(e)[:200])
                if attempt >= len(RETRY_WAITS):
                    raise Transient("model unavailable after retries: " + str(e)[:300]) from None
                wait = RETRY_WAITS[attempt] * self.retry_scale
                after = getattr(e, "after", None)
                if after is not None:
                    wait = max(wait, after * self.retry_scale)
                attempt += 1
                self.retries += 1
                if deadline - self.clock() < wait + 10:
                    raise OutOfTime("no time to retry: " + str(e)[:200]) from None
                await self.sleep(wait)

    async def _once(self, messages, tools):
        body = self.body(messages, tools)
        if not body.get("stream"):
            r = await self.client.post(self.url, json=body)
            self._check(r.status_code, r.text)
            data = r.json()
            if not isinstance(data, dict) or not data.get("choices"):
                if isinstance(data, dict) and data.get("error"):
                    raise Transient("error body: " + json.dumps(data["error"])[:300])
                raise Transient("response without choices")
            choice = data["choices"][0]
            reply = Reply()
            m = choice.get("message") or {}
            reply.add_delta({k: v for k, v in m.items() if k != "tool_calls"})
            for i, c in enumerate(m.get("tool_calls") or []):
                reply.add_call({**c, "index": i})
            reply.finish = choice.get("finish_reason") or "stop"
            reply.usage = data.get("usage")
            return reply.message(), reply.finish, reply.usage or {}
        async with self.client.stream("POST", self.url, json=body) as r:
            if r.status_code != 200:
                text = (await r.aread()).decode("utf-8", "replace")
                self._check(r.status_code, text)
            ctype = r.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                data = json.loads((await r.aread()).decode("utf-8", "replace"))
                if not data.get("choices"):
                    raise Transient("non-stream reply without choices")
                reply = Reply()
                m = data["choices"][0].get("message") or {}
                reply.add_delta({k: v for k, v in m.items() if k != "tool_calls"})
                for i, c in enumerate(m.get("tool_calls") or []):
                    reply.add_call({**c, "index": i})
                return reply.message(), data["choices"][0].get("finish_reason") or "stop", data.get("usage") or {}
            reply = Reply()
            done = False
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                if payload == "[DONE]":
                    done = True
                    break
                chunk = json.loads(payload)
                if chunk.get("error"):
                    err = chunk["error"]
                    msg = json.dumps(err)[:500]
                    named = {str(err.get("type")), str(err.get("code"))} if isinstance(err, dict) else set()
                    if named & {"invalid_request_error", "context_length_exceeded", "400"} or CONTEXT_FULL.search(msg):
                        raise BadRequest(msg)
                    raise Transient("stream error: " + msg)
                if chunk.get("usage"):
                    reply.usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    reply.add_delta(choice.get("delta") or {})
                    if choice.get("finish_reason"):
                        reply.finish = choice["finish_reason"]
            if reply.finish is None:
                raise Transient("stream ended without a finish reason" + (" after [DONE]" if done else ""))
            return reply.message(), reply.finish, reply.usage or {}

    def _check(self, status, text):
        if status == 200:
            return
        if status in RETRYABLE or status >= 500:
            after = retry_hint(text) if status in (429, 503) else None
            raise Transient("HTTP %d %s" % (status, text[:300]), after=after)
        if status in (400, 413, 422):
            raise BadRequest("HTTP %d %s" % (status, text[:1500]))
        raise BadRequest("HTTP %d %s" % (status, text[:600]))


def usage_numbers(usage):
    usage = usage or {}
    inp = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or usage.get("cache_read_input_tokens") or 0)
    return inp, out, cached
