"""Veritas 3: evidence-led engineering agent for the PLE serve protocol.

Flow per task: survey the container -> WORK (author, full tools) -> completion
gate (registered deliverables validated) -> VERIFY (fresh-context checker,
read-only, enforced by snapshot/restore) -> REPAIR (author context + findings,
transactional) -> final message. Every phase has a time and token budget; a
cancel or the deadline always ends with `done` and the best summary so far.
"""

import asyncio
import copy
import hashlib
import json
import os
import posixpath
import re
import time
from pathlib import Path

import docs_local
import llm
import mcp_client
import prompts
from bridge import Bridge, Cancelled, b64, clean, dump
from vt import units as vt_units
from vt import checks as vt_checks

HERE = Path(__file__).resolve().parent
TOOLKIT_DIR = HERE / "vt"
REMOTE_VT = "/tmp/vt"
READ_ONLY = {"read_file", "inspect", "view_image", "validate", "calculate", "checkpoint", "track", "mcp_find"}
PARALLEL = {"read_file", "inspect", "view_image", "validate", "calculate"}
TEXT_LIMIT = 24000


def env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def env_float(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


class Config:
    def __init__(self):
        self.token_budget = env_int("VERITAS_TOKEN_BUDGET", 40_000_000)
        self.max_turns = env_int("VERITAS_MAX_TURNS", 400)
        self.verify = os.environ.get("VERITAS_VERIFY", os.environ.get("VERITAS_AUDIT", "1")) == "1"
        self.rounds = env_int("VERITAS_ROUNDS", 1)
        self.work_share = env_float("VERITAS_WORK_SHARE", 0.62)
        self.verify_share = env_float("VERITAS_VERIFY_SHARE", 0.14)
        self.compact_at = env_int("VERITAS_COMPACT_AT", 0)
        self.keep_recent = env_int("VERITAS_KEEP_RECENT", 14)
        self.survey = os.environ.get("VERITAS_SURVEY", "1") == "1"
        self.toolkit = os.environ.get("VERITAS_TOOLKIT", "1") == "1"
        self.gate_nudges = env_int("VERITAS_GATE_NUDGES", 3)


def clip(text, n=TEXT_LIMIT):
    text = text if isinstance(text, str) else str(text)
    if len(text) <= n:
        return text
    head = n * 2 // 3
    return text[:head] + "\n[... %d chars omitted; request a narrower slice ...]\n" % (len(text) - n) + text[-(n - head) :]


def tool(name, description, props, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": props, "required": required},
        },
    }


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}
STRS = {"type": "array", "items": S}

BASE_TOOLS = [
    tool("exec", "Run a bash command in the task container (fresh shell in the workdir). Keep output short; default timeout 120 s, up to the task's exec limit.", {"command": S, "timeout_sec": I}, ["command"]),
    tool("read_file", "Read a file as text. PDF, DOCX, XLSX, PPTX, IFC, DXF (summary with all text, layers, dimensions), EML and ZIP are converted to text automatically. Use offset/length (characters) to page through; for PDFs you may pass pages like '3-5'.", {"path": S, "offset": I, "length": I, "pages": S}, ["path"]),
    tool("write_file", "Write UTF-8 text to a file (creates folders). append=true adds to the end, for large files in parts.", {"path": S, "content": S, "append": B}, ["path", "content"]),
    tool("edit_file", "Replace an exact text snippet in a UTF-8 file. Fails if `old` is not found or is ambiguous unless replace_all is true.", {"path": S, "old": S, "new": S, "replace_all": B}, ["path", "old", "new"]),
    tool("inspect", "Structure of a document. mode=summary (pages/sheets/sections/entity counts), words (PDF words with positions on `page`, 1-based), find (search `query` in a PDF, returns pages and positions).", {"path": S, "mode": S, "page": I, "query": S}, ["path"]),
    tool("view_image", "Look at an image or a PDF page (page is 1-based). crop=[x0,y0,x1,y1] as fractions of the page (0..1, origin top-left) zooms in; max_px sets the output size (default 1600, max 2400). Use crops to read small text on drawings.", {"path": S, "page": I, "crop": {"type": "array", "items": {"type": "number"}}, "max_px": I}, ["path"]),
    tool("register", "Declare the task contract: exact deliverable paths (files the task asks you to produce), requirements (one per item: deliverables, hard constraints, objective, checks), whether application (MCP) actions are required, or answer_only when no files or actions are needed. Call again to update; deliverables may only be added.", {"deliverables": STRS, "requirements": STRS, "application": B, "answer_only": B}, ["deliverables", "requirements"]),
    tool("track", "Update a registered requirement's status with evidence. status: met | open | n/a | blocked.", {"id": I, "status": S, "evidence": S}, ["id", "status", "evidence"]),
    tool("validate", "Check a deliverable file: exists, format integrity (Office/PDF/ZIP/IFC/JSON/CSV/py), formula caches and error cells. Optional cells_json: [{\"sheet\",\"cell\",\"expected\",\"tol\"}] for xlsx values. Does not judge engineering content.", {"path": S, "cells_json": S}, ["path"]),
    tool("calculate", "Deterministic engineering math. expression: units-aware arithmetic, e.g. '12 kip*ft / (2.5 in^3) to psi' or 'sqrt(3)*480 V*100 A to kW'. Or method with data_json: balance {terms,target,tol}, select {constraints,groups}, convert {value,from,to}.", {"expression": S, "method": S, "data_json": S}, []),
    tool("checkpoint", "Save a compact handoff (requirements, sources, decisions, results, file states, remaining work). Kept by the harness and restored after context condensation.", {"summary": S}, ["summary"]),
    tool("confirm_action", "Record the read-back evidence that a required application (MCP) action took effect, after a separate query of the application's state.", {"evidence": S}, ["evidence"]),
]
MCP_FIND = tool("mcp_find", "Search the task's MCP tools by keyword; returns names, descriptions and input schemas.", {"query": S, "server": S}, ["query"])
MCP_CALL = tool("mcp_call", "Call a task MCP tool by server and tool name with a JSON object of arguments.", {"server": S, "tool": S, "arguments": {"type": "object"}}, ["tool", "arguments"])


class Agent:
    def __init__(self, bridge, model, config=None):
        self.b = bridge
        self.model = model
        self.cfg = config or Config()
        self.phase = "work"
        self.contract = None
        self.requirements = []
        self.verified = {}
        self.cell_checks = {}
        self.summary = ""
        self.final_text = ""
        self.last_text = ""
        self.partial = ""
        self.action_evidence = ""
        self.tokens = 0
        self.inputs = 0
        self.outputs = 0
        self.cached = 0
        self.turns = 0
        self.tool_counts = {}
        self.repeats = {}
        self.errors_in_row = 0
        self.wrote = False
        self.python = True
        self.toolkit_ready = False
        self.env_facts = ""
        self.sessions = {s["url"]: mcp_client.Session(bridge, s) for s in bridge.mcp_servers}
        self.mcp_direct = {}
        self.mcp_catalog_mode = True
        self.events = []
        self.verify_exec = False
        self.phase_deadline = bridge.deadline
        self.token_cap = self.cfg.token_budget
        window = getattr(model, "window", 128_000)
        self.compact_at = self.cfg.compact_at or min(int(window * 0.6), 300_000)
        reserve = min(300.0, max(45.0, bridge.limit * 0.04))
        self.reserve = min(reserve, bridge.limit * 0.25)

    # ---------- bookkeeping ----------
    def note(self, kind, **data):
        self.events.append({"t": round(self.b.elapsed(), 1), "phase": self.phase, "kind": kind, **data})

    def usable_end(self):
        return self.b.deadline - self.reserve

    def time_left(self):
        return min(self.phase_deadline, self.usable_end()) - self.b.clock()

    def resolve(self, path):
        path = clean(path).strip()
        if not path:
            raise ValueError("empty path")
        return posixpath.normpath(posixpath.join(self.b.workdir, path))

    async def account(self, usage):
        inp, out, cached = llm.usage_numbers(usage)
        self.inputs += inp
        self.outputs += out
        self.cached += cached
        self.tokens += inp + out
        await self.b.usage(self.model.name or None, inp, out, cached)
        return inp

    # ---------- environment ----------
    async def survey(self):
        cmd = (
            "echo \"PY=$(command -v python3 || true)\"; "
            "python3 - <<'EOF' 2>/dev/null\n"
            "import importlib.util as u, sys\n"
            "mods=['numpy','scipy','pandas','openpyxl','docx','pptx','reportlab','fitz','pypdf','PyPDF2','pdfplumber','matplotlib','ifcopenshell','shapely','sympy','networkx','ezdxf','PIL','xlsxwriter','pint','CoolProp','fpdf']\n"
            "print('PYVER='+sys.version.split()[0]); print('PYMODS='+','.join(m for m in mods if u.find_spec(m)))\n"
            "EOF\n"
            "echo \"BINS=$(for b in soffice libreoffice pdftoppm pdftotext mutool qpdf convert gs ifcconvert blender node; do command -v $b >/dev/null 2>&1 && printf '%s,' $b; done)\"; "
            "echo \"WHOAMI=$(id -un 2>/dev/null) PWD=$(pwd)\"; "
            "echo '--- top-level listing'; ls -la 2>/dev/null | head -40; "
            "echo '--- tree (depth 3, first 150)'; find . -maxdepth 3 -not -path '*/.*' 2>/dev/null | head -150; "
            "echo \"FILES=$(find . -type f 2>/dev/null | wc -l) SIZE=$(du -sh . 2>/dev/null | cut -f1)\""
        )
        try:
            r = await self.b.exec(cmd, 60)
        except Cancelled:
            raise
        except Exception as e:
            self.env_facts = "Environment survey failed: " + str(e)[:200]
            return
        out = r.get("output") or ""
        self.python = bool(re.search(r"^PY=/\S+", out, re.M))
        self.env_facts = clip(out, 9000)
        self.note("survey", python=self.python)

    async def install_toolkit(self):
        if not self.python:
            return
        files = sorted(p for p in TOOLKIT_DIR.glob("*.py"))
        try:
            for p in files:
                await self.b.write_bytes(REMOTE_VT + "/" + p.name, p.read_bytes())
            r = await self.b.exec("python3 %s/vt.py selftest" % REMOTE_VT, 60)
            self.toolkit_ready = r.get("exit_code") == 0 and "ok" in (r.get("output") or "")
        except Cancelled:
            raise
        except Exception as e:
            self.note("toolkit_failed", error=str(e)[:200])
        self.note("toolkit", ready=self.toolkit_ready)

    async def prepare_mcp(self):
        catalog = []
        total_chars = 0
        for url, s in self.sessions.items():
            try:
                tools = await s.list_tools()
            except Cancelled:
                raise
            except Exception as e:
                catalog.append("%s: tool list failed (%s); use mcp_find to retry" % (s.name, str(e)[:200]))
                continue
            total_chars += len(dump(tools))
            catalog.append("%s (%s): %d tools: %s" % (s.name, url, len(tools), ", ".join(t["name"] for t in tools[:120])))
        count = sum(len(s.tools or []) for s in self.sessions.values())
        self.mcp_catalog_mode = not (0 < count <= 60 and total_chars <= 60_000)
        if not self.mcp_catalog_mode:
            taken = set()
            for s in self.sessions.values():
                for t in s.tools or []:
                    fname = mcp_client.function_name(s.name, t["name"], taken)
                    schema = mcp_client.sanitize_schema(t.get("inputSchema") or {"type": "object", "properties": {}})
                    if schema.get("type") != "object":
                        schema = {"type": "object", "properties": {}}
                    self.mcp_direct[fname] = (s, t["name"], tool(fname, (t.get("description") or t["name"])[:900], schema.get("properties", {}), schema.get("required", [])))
        return "\n".join(catalog)

    def tools_for(self, phase):
        tools = list(BASE_TOOLS)
        if phase == "verify":
            allowed = {"read_file", "inspect", "view_image", "validate", "calculate"}
            if self.verify_exec:
                allowed.add("exec")
            # Application mutations cannot be rolled back by filesystem snapshots.
            return [t for t in tools if t["function"]["name"] in allowed]
        if self.sessions:
            if self.mcp_catalog_mode:
                tools += [MCP_FIND, MCP_CALL]
            else:
                tools += [MCP_FIND, MCP_CALL] + [v[2] for v in self.mcp_direct.values()]
        else:
            tools = [t for t in tools if t["function"]["name"] != "confirm_action"]
        return tools

    # ---------- tool implementations ----------
    async def run_tool(self, name, args):
        if self.phase == "verify" and name not in {t["function"]["name"] for t in self.tools_for("verify")}:
            raise PermissionError("tool unavailable during verification")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        self.tool_counts[name] = self.tool_counts.get(name, 0) + 1
        if name == "exec":
            cmd = args.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ValueError("command required")
            budget = max(1, int(self.time_left() - 5))
            # Even a command that times out may have changed any output.
            self.verified.clear()
            r = await self.b.exec(cmd, args.get("timeout_sec") or 120, budget=budget)
            if self.phase != "verify":
                self.wrote = True
            out = r["output"]
            tail = ""
            if r.get("timed_out"):
                tail = "\n[timed out; use a shorter command or a longer timeout_sec]"
            if r.get("truncated"):
                tail += "\n[output truncated by the evaluator; filter with head/grep]"
            return "exit_code=%s\n%s%s" % (r.get("exit_code"), clip(out), tail), []
        if name == "read_file":
            path = self.resolve(args["path"])
            data, truncated, size = await self.b.read_bytes(path)
            text = docs_local.to_text(path, data, args.get("pages"))
            off = max(0, int(args.get("offset") or 0))
            length = min(60000, max(200, int(args.get("length") or 20000)))
            chunk = text[off : off + length]
            more = off + length < len(text)
            head = "[%s: %d bytes, %d chars of text%s; showing %d-%d%s]\n" % (
                path, size, len(text), ", file truncated at 10 MB" if truncated else "", off, off + len(chunk),
                "; continue with offset=%d" % (off + len(chunk)) if more else "",
            )
            return head + chunk, []
        if name == "write_file":
            if self.phase == "verify":
                raise PermissionError("read-only phase")
            path = self.resolve(args["path"])
            content = args.get("content")
            if not isinstance(content, str):
                raise ValueError("content must be a string")
            if args.get("append"):
                r = await self.b.request("write_file", path=path, content_b64=b64(content), append=True, timeout=240)
                if not r.get("ok"):
                    raise OSError(r.get("error") or "append failed")
            else:
                await self.b.write_bytes(path, content)
            self.wrote = True
            self.verified.pop(path, None)
            return "wrote %d bytes to %s%s" % (len(content.encode()), path, " (appended)" if args.get("append") else ""), []
        if name == "edit_file":
            if self.phase == "verify":
                raise PermissionError("read-only phase")
            path = self.resolve(args["path"])
            data, truncated, _ = await self.b.read_bytes(path)
            if truncated:
                raise ValueError("file over 10 MB; edit with exec")
            text = data.decode("utf-8")
            old, new = args.get("old") or "", args.get("new")
            if not old or not isinstance(new, str):
                raise ValueError("old and new required")
            count = text.count(old)
            if count == 0:
                raise ValueError("`old` not found; read the file and copy the exact text")
            if count > 1 and not args.get("replace_all"):
                raise ValueError("`old` occurs %d times; add context or set replace_all" % count)
            text = text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1)
            await self.b.write_bytes(path, text)
            self.wrote = True
            self.verified.pop(path, None)
            return "replaced %d occurrence(s) in %s" % (count if args.get("replace_all") else 1, path), []
        if name == "inspect":
            path = self.resolve(args["path"])
            data, truncated, size = await self.b.read_bytes(path)
            out = docs_local.inspect(path, data, args.get("mode") or "summary", args.get("page"), args.get("query"))
            return clip(out), []
        if name == "view_image":
            path = self.resolve(args["path"])
            data, truncated, size = await self.b.read_bytes(path)
            if truncated:
                raise ValueError("file over 10 MB; convert or crop it with exec first")
            url, info = docs_local.image(path, data, args.get("page"), args.get("crop"), args.get("max_px"))
            return info, [url]
        if name == "register":
            return self.register(args), []
        if name == "track":
            return self.track(args), []
        if name == "validate":
            path = self.resolve(args["path"])
            cells = None
            if args.get("cells_json"):
                cells = json.loads(args["cells_json"])
                if not isinstance(cells, list):
                    raise ValueError("cells_json must be a JSON array")
            info = await self.validate(path, cells)
            return dump(info), []
        if name == "calculate":
            return dump(self.calculate(args)), []
        if name == "checkpoint":
            self.summary = clip(str(args.get("summary") or ""), 16000)
            return "checkpoint saved (%d chars)" % len(self.summary), []
        if name == "confirm_action":
            ev = str(args.get("evidence") or "").strip()
            calls = sum(s.mutations for s in self.sessions.values())
            if calls < 2 or len(ev) < 10:
                raise ValueError("needs an application action and a separate read-back call first")
            self.action_evidence = clip(ev, 3000)
            return "application evidence recorded", []
        if name == "mcp_find":
            return await self.mcp_find(args), []
        if name == "mcp_call":
            return await self.mcp_call(args.get("server"), args.get("tool"), args.get("arguments"))
        if name in self.mcp_direct:
            s, tname, _ = self.mcp_direct[name]
            return await self.mcp_call(s.name, tname, args)
        raise ValueError("unknown tool " + name)

    def register(self, args):
        paths = args.get("deliverables")
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
            raise ValueError("deliverables must be a list of paths")
        paths = [self.resolve(p) for p in paths]
        reqs = args.get("requirements")
        if isinstance(reqs, str):
            reqs = [r.strip(" -*\t") for r in reqs.splitlines() if r.strip(" -*\t")]
        if not isinstance(reqs, list):
            raise ValueError("requirements must be a list of strings")
        application = bool(args.get("application"))
        if self.contract:
            lost = set(self.contract["deliverables"]) - set(paths)
            if lost:
                paths = self.contract["deliverables"] + [p for p in paths if p not in self.contract["deliverables"]]
            application = application or self.contract["application"]
        answer_only = bool(args.get("answer_only")) and not paths and not application
        self.contract = {"deliverables": paths, "application": application, "answer_only": answer_only}
        old = {r["text"]: r for r in self.requirements}
        self.requirements = [
            old.get(str(t), {"text": clip(str(t), 600), "status": "open", "evidence": ""}) for t in reqs[:80]
        ]
        lines = ["%d. [%s] %s" % (i + 1, r["status"], r["text"][:160]) for i, r in enumerate(self.requirements)]
        return "registered %d deliverable(s), %d requirement(s)%s\n%s" % (
            len(paths), len(self.requirements), "; application actions required" if application else "", "\n".join(lines))

    def track(self, args):
        i = int(args.get("id") or 0) - 1
        if not 0 <= i < len(self.requirements):
            raise ValueError("unknown requirement id; ids are 1..%d" % len(self.requirements))
        status = str(args.get("status") or "").lower().strip()
        if status not in ("met", "open", "n/a", "blocked"):
            raise ValueError("status must be met, open, n/a or blocked")
        self.requirements[i].update(status=status, evidence=clip(str(args.get("evidence") or ""), 600))
        open_ = sum(r["status"] == "open" for r in self.requirements)
        return "requirement %d -> %s (%d still open)" % (i + 1, status, open_)

    def calculate(self, args):
        if args.get("expression"):
            return vt_units.evaluate(str(args["expression"]))
        method = args.get("method")
        data = json.loads(args.get("data_json") or "{}")
        if method == "balance":
            return vt_checks.balance(data)
        if method == "select":
            return vt_checks.select(data)
        if method == "convert":
            return {"value": vt_units.convert(float(data["value"]), data["from"], data["to"]), "unit": data["to"]}
        raise ValueError("give an expression, or method balance|select|convert")

    async def validate(self, path, cells=None):
        if cells is not None and self.phase != "verify":
            self.cell_checks[path] = cells
        if cells is None:
            cells = self.cell_checks.get(path)
        if not self.python or not self.toolkit_ready:
            r = await self.b.exec("test -e %s && (stat -c '%%s' %s 2>/dev/null || wc -c < %s)" % ((_shq(path),) * 3), 30)
            ok = r.get("exit_code") == 0 and (r.get("output") or "0").strip() not in ("", "0")
            info = {"path": path, "ok": ok, "checks": ["exists and non-empty only (no python3 in task container)"]}
            if not ok:
                info["errors"] = ["missing or empty"]
        else:
            r = await self.b.exec("python3 %s/vt.py validate %s" % (REMOTE_VT, _shq(dump({"path": path, "cells": cells}))), 90)
            try:
                info = json.loads((r.get("output") or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                info = {"path": path, "ok": False, "errors": ["validator failed: " + clip(r.get("output") or "", 600)]}
        if info.get("ok"):
            self.verified[path] = info
        else:
            self.verified.pop(path, None)
        return info

    async def mcp_find(self, args):
        q = str(args.get("query") or "").lower()
        words = [w for w in re.split(r"\W+", q) if w]
        out = []
        for s in self.sessions.values():
            if args.get("server") and args["server"] not in (s.name, s.url):
                continue
            try:
                tools = await s.list_tools()
            except Cancelled:
                raise
            except Exception as e:
                out.append({"server": s.name, "error": str(e)[:300]})
                continue
            scored = []
            for t in tools:
                hay = (t["name"] + " " + (t.get("description") or "")).lower()
                score = sum(w in hay for w in words) + (2 if q and q in t["name"].lower() else 0)
                if score or not words:
                    scored.append((score, t))
            scored.sort(key=lambda x: -x[0])
            for _, t in scored[:12]:
                out.append({"server": s.name, "tool": t["name"], "description": (t.get("description") or "")[:400], "input_schema": t.get("inputSchema")})
        return clip(dump(out or [{"note": "no match; try other keywords"}]))

    async def mcp_call(self, server, name, arguments):
        if not name:
            raise ValueError("tool name required")
        sessions = list(self.sessions.values())
        target = None
        for s in sessions:
            if server in (s.name, s.url) or (not server and len(sessions) == 1):
                target = s
        if target is None:
            for s in sessions:
                if s.tools and any(t["name"] == name for t in s.tools):
                    target = s
        if target is None:
            raise ValueError("unknown MCP server; use one of " + ", ".join(s.name for s in sessions))
        if isinstance(arguments, str):
            arguments = json.loads(arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        budget = max(5, int(min(600, self.time_left() - 5)))
        result = await target.call_tool(name, arguments, timeout=budget)
        text, images = mcp_client.render_result(result)
        if self.phase != "verify":
            self.wrote = True
        return clip(text), images[:4]

    # ---------- transactional snapshots (inside the task container) ----------
    def snap_paths(self):
        return list((self.contract or {}).get("deliverables", []))

    async def snapshot(self, tag):
        paths = self.snap_paths()
        if not (paths and self.toolkit_ready):
            return None
        r = await self.b.exec("python3 %s/vt.py snap save %s %s" % (REMOTE_VT, tag, _shq(dump(paths))), 120)
        try:
            info = json.loads((r.get("output") or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        hashes = info.get("hashes") if isinstance(info, dict) else None
        if r.get("exit_code") != 0 or not isinstance(hashes, dict) or set(hashes) != set(paths):
            return None
        self.note("snapshot", tag=tag, files=len(hashes))
        return info.get("hashes")

    async def hashes(self):
        paths = self.snap_paths()
        if not (paths and self.toolkit_ready):
            return None
        r = await self.b.exec("python3 %s/vt.py snap hash x %s" % (REMOTE_VT, _shq(dump(paths))), 120)
        try:
            return json.loads((r.get("output") or "").strip().splitlines()[-1]).get("hashes")
        except (ValueError, IndexError):
            return None

    async def restore(self, tag, before):
        paths = list(before)
        self.verified.clear()
        previous = self.final_text
        self.final_text = "Restore could not be confirmed. Check the deliverables before use."
        r = await self.b.exec("python3 %s/vt.py snap restore %s %s" % (REMOTE_VT, tag, _shq(dump(paths))), 120)
        self.note("restore", tag=tag, output=(r.get("output") or "")[-300:])
        if r.get("exit_code") != 0 or await self.hashes() != before:
            raise RuntimeError("unconfirmed restore: " + tag)
        self.final_text = previous

    # ---------- completion gate ----------
    async def gate(self):
        """Return a list of concrete problems blocking completion (empty = ok)."""
        if not self.contract:
            if not self.wrote and not self.sessions:
                return []
            return ["Call `register` with the exact deliverable paths and requirements (or answer_only=true) before finishing."]
        if self.contract["answer_only"]:
            return []
        problems = []
        for path in self.contract["deliverables"]:
            info = await self.validate(path)
            if not info.get("ok"):
                problems.append("%s: %s" % (path, "; ".join(info.get("errors") or ["failed validation"])))
            elif info.get("warnings"):
                problems.append("%s warnings: %s" % (path, "; ".join(info["warnings"])[:400]))
        if self.contract["application"] and self.sessions and not self.action_evidence:
            problems.append("Application actions are required: perform them via MCP, read the state back, then call confirm_action.")
        open_ = [str(i + 1) for i, r in enumerate(self.requirements) if r["status"] == "open"]
        if open_ and len(open_) <= len(self.requirements):
            problems.append("Requirements still open: %s. Satisfy them and `track` each (met / n/a / blocked with evidence)." % ", ".join(open_[:30]))
        return problems

    # ---------- conversation loop ----------
    def status_line(self, extra=""):
        left = self.time_left()
        total = self.b.remaining()
        return "[%s | %d min left in phase, %d min total | tokens %.1fM of %.1fM]%s" % (
            self.phase, max(0, left) // 60, max(0, total) // 60, self.tokens / 1e6, self.token_cap / 1e6, (" " + extra) if extra else "")

    async def call_model(self, messages, tools, deadline=None):
        deadline = deadline or (min(self.phase_deadline, self.usable_end()))
        msg, finish, usage = await self.model.complete(messages, tools, deadline)
        await self.account(usage)
        self.turns += 1
        return msg, finish, usage

    async def execute_calls(self, calls):
        results = [None] * len(calls)

        async def one(i, c):
            fn = c.get("function") or {}
            name = fn.get("name") or ""
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
                if args is None:
                    args = {}
            except ValueError:
                results[i] = ("ERROR: arguments were not valid JSON (possibly cut at the output limit). Send smaller pieces, e.g. write_file with append=true.", [])
                return
            key = hashlib.sha256((name + dump(args)).encode()).hexdigest()
            seen = self.repeats.get(key, 0)
            self.repeats[key] = seen + 1
            if seen >= 3 and name not in READ_ONLY:
                results[i] = ("BLOCKED: identical call repeated %d times. Inspect the current state and change approach." % (seen + 1), [])
                self.note("repeat_block", tool=name)
                return
            try:
                text, images = await self.run_tool(name, args)
                self.errors_in_row = 0
                results[i] = (text, images)
            except Cancelled:
                raise
            except Exception as e:
                self.errors_in_row += 1
                results[i] = ("ERROR %s: %s" % (type(e).__name__, clip(str(e), 1500)), [])

        i = 0
        while i < len(calls):
            j = i
            while j < len(calls) and j - i < 6 and (calls[j].get("function") or {}).get("name") in PARALLEL:
                j += 1
            if j > i + 1:
                await asyncio.gather(*(one(k, calls[k]) for k in range(i, j)))
                i = j
            else:
                await one(i, calls[i])
                i += 1
        return results

    def estimate(self, messages):
        n = 0
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                n += len(c)
            elif isinstance(c, list):
                for p in c:
                    n += 6000 if p.get("type") == "image_url" else len(p.get("text") or "")
            n += len(dump(m.get("tool_calls") or []))
            n += len(m.get("reasoning_content") or "") // 2
        return n // 3

    def elide(self, groups, keep):
        """Shrink old tool outputs and drop old images; keeps call/result pairing."""
        changed = 0
        for g in groups[:-keep] if keep else groups:
            for m in g:
                c = m.get("content")
                if m.get("role") == "tool" and isinstance(c, str) and len(c) > 1500:
                    m["content"] = c[:700] + "\n[older output elided; re-run the tool if needed]"
                    changed += 1
                elif m.get("role") == "user" and isinstance(c, list):
                    text = " ".join(p.get("text", "") for p in c if p.get("type") == "text")
                    m["content"] = (text + " [older images elided]").strip()
                    changed += 1
                elif m.get("role") == "assistant" and isinstance(m.get("reasoning_content"), str) and len(m["reasoning_content"]) > 2000:
                    m["reasoning_content"] = m["reasoning_content"][:1000]
        return changed

    def state_text(self):
        parts = []
        if self.contract:
            parts.append("Registered deliverables: " + ", ".join(self.contract["deliverables"]) + (" (+ application actions)" if self.contract["application"] else ""))
        if self.requirements:
            parts.append("Requirements:\n" + "\n".join("%d. [%s] %s%s" % (i + 1, r["status"], r["text"][:200], (" -- " + r["evidence"][:160]) if r["evidence"] else "") for i, r in enumerate(self.requirements)))
        if self.verified:
            parts.append("Validated files: " + ", ".join("%s (%s bytes)" % (p, v.get("bytes")) for p, v in self.verified.items()))
        if self.action_evidence:
            parts.append("Application evidence: " + self.action_evidence[:800])
        return "\n".join(parts)

    async def compact(self, base, groups):
        """Summarize earlier turns into a handoff; keep recent groups."""
        keep = groups[-4:]
        older = groups[:-4]
        if not older:
            return groups
        messages = base + [m for g in groups for m in g] + [{"role": "user", "content": prompts.SUMMARIZE}]
        text = ""
        try:
            deadline = min(self.usable_end(), self.b.clock() + 600)
            msg, _, _ = await self.call_model(self.shrink_for_summary(messages), self.tools_for(self.phase), deadline)
            text = msg.get("content") or ""
        except (llm.ContextOverflow, llm.BadRequest, llm.Transient, llm.OutOfTime) as e:
            self.note("summary_failed", error=str(e)[:200])
        note = (
            "Earlier turns were condensed. Handoff notes (verify against the files):\n" + clip(text or self.summary or "(no notes)", 30000)
            + ("\nLast checkpoint:\n" + clip(self.summary, 8000) if self.summary and text else "")
            + "\n\nHarness state:\n" + self.state_text()
        )
        self.note("compacted", dropped=len(older))
        return [[{"role": "user", "content": note}, {"role": "assistant", "content": "Understood. Continuing from the handoff."}]] + keep

    def shrink_for_summary(self, messages):
        out = []
        for m in messages:
            m = dict(m)
            c = m.get("content")
            if m.get("role") == "tool" and isinstance(c, str) and len(c) > 3000:
                m["content"] = c[:1500] + "\n[...]\n" + c[-800:]
            if isinstance(c, list):
                m["content"] = " ".join(p.get("text", "") for p in c if p.get("type") == "text") or "[image]"
            out.append(m)
        budget = int(self.model.window * 0.7 * 3)
        while sum(len(dump(m)) for m in out) > budget and len(out) > 4:
            del out[2]
            while len(out) > 2 and out[2].get("role") == "tool":
                del out[2]
        return out

    async def loop(self, base, groups, tools_phase, max_nudges=None, on_final=None):
        """Generic agent loop. Returns (final_text or '', groups, finished)."""
        nudges = 0
        empty = 0
        hint = ""
        overflow = 0
        max_nudges = self.cfg.gate_nudges if max_nudges is None else max_nudges
        while self.turns < self.cfg.max_turns:
            if self.time_left() < 20 or self.tokens >= self.token_cap:
                return "", groups, False
            if self.b.cancelled.is_set():
                raise Cancelled("cancelled")
            if self.estimate(base + [m for g in groups for m in g]) > self.compact_at:
                if self.elide(groups, self.cfg.keep_recent) == 0 or self.estimate(base + [m for g in groups for m in g]) > self.compact_at * 0.85:
                    groups = await self.compact(base, groups)
            extra = hint
            hint = ""
            if self.time_left() < 240 or self.tokens > self.token_cap * 0.9:
                extra += " Budget nearly exhausted: finish the deliverables now and give the final answer."
            elif self.turns and self.turns % 25 == 0:
                extra += " Consider a checkpoint."
            status = {"role": "user", "content": self.status_line(extra)}
            if groups and groups[-1] and groups[-1][-1].get("role") == "user" and isinstance(groups[-1][-1].get("content"), list):
                groups[-1][-1]["content"] = [{"type": "text", "text": status["content"]}] + groups[-1][-1]["content"]
                status = None
            messages = base + [m for g in groups for m in g] + ([status] if status else [])
            try:
                msg, finish, _ = await self.call_model(messages, self.tools_for(tools_phase))
            except llm.ContextOverflow as e:
                overflow += 1
                self.note("overflow", error=str(e)[:200])
                self.compact_at = max(20_000, int(self.compact_at * 0.6))
                self.elide(groups, 4)
                if overflow > 1:
                    groups = await self.compact(base, groups)
                if overflow > 4:
                    return "", groups, False
                continue
            except llm.BadRequest as e:
                if self.sessions and not self.mcp_catalog_mode and re.search(r"tool|function|schema|parameter", str(e), re.I):
                    self.mcp_catalog_mode = True
                    self.note("mcp_catalog_fallback", error=str(e)[:200])
                    continue
                raise
            group = ([status] if status else []) + [msg]
            calls = msg.get("tool_calls") or []
            text = (msg.get("content") or "").strip()
            if not calls:
                if finish == "length" and text:
                    groups.append(group)
                    hint = "Your reply hit the output limit. Continue exactly where it stopped."
                    if tools_phase != "verify":
                        self.partial = (self.partial + "\n" + text) if self.partial else text
                    continue
                if not text:
                    empty += 1
                    groups.append(group + [{"role": "user", "content": "Your reply was empty. Call a tool to continue, or give the final answer."}])
                    if empty >= 3:
                        return "", groups, False
                    continue
                if on_final is not None:
                    problems = await on_final(text)
                    if problems and nudges < max_nudges:
                        nudges += 1
                        groups.append(group)
                        hint = "Not finished yet:\n- " + "\n- ".join(problems) + "\nContinue working (do not just restate the summary)."
                        self.final_text = self.partial + text if self.partial else text
                        self.partial = ""
                        self.note("gate_nudge", problems=problems[:5])
                        continue
                    if problems:
                        self.note("gate_unresolved", problems=problems[:5])
                        if tools_phase == "repair":
                            return "", groups, False
                        text = "Unresolved checks:\n- " + "\n- ".join(problems[:5]) + "\n\n" + text
                groups.append(group)
                if self.partial and tools_phase != "verify":
                    text = self.partial + "\n" + text
                    self.partial = ""
                return text, groups, True
            if text:
                self.last_text = text
            results = await self.execute_calls(calls)
            images = []
            for c, (res, imgs) in zip(calls, results):
                group.append({"role": "tool", "tool_call_id": c["id"], "content": res})
                images.extend(imgs)
            if images:
                group.append({"role": "user", "content": [{"type": "text", "text": "Images requested above, in order:"}] + [{"type": "image_url", "image_url": {"url": u}} for u in images[:6]]})
            if self.errors_in_row >= 6:
                hint = "Six tool errors in a row: stop, re-read the task and the error messages, and change approach."
                self.errors_in_row = 0
            groups.append(group)
        return "", groups, False

    # ---------- phases ----------
    def task_message(self, catalog):
        t = self.b.task
        parts = ["TASK (verbatim):\n" + (t.get("instruction") or "")]
        parts.append("Workdir: %s. Time limit: %s. Exec timeout cap: %s s." % (self.b.workdir, "%d min" % (self.b.limit // 60), self.b.exec_cap))
        if self.sessions:
            parts.append("Task MCP servers:\n" + catalog + ("\nUse mcp_find to see schemas, then mcp_call." if self.mcp_catalog_mode else "\nTheir tools are available as mcp_<server>__<tool> functions."))
        if self.env_facts:
            parts.append("Environment survey (automatic):\n" + self.env_facts)
        if self.toolkit_ready:
            parts.append("Toolkit installed at /tmp/vt (python3 /tmp/vt/vt.py help).")
        elif not self.python:
            parts.append("python3 was NOT found in the task container: use shell tools; the harness's calculate/inspect/view_image tools still work.")
        return "\n\n".join(parts)

    async def work(self, catalog, share):
        self.phase = "work"
        self.phase_deadline = self.b.start + (self.usable_end() - self.b.start) * share
        self.token_cap = int(self.cfg.token_budget * share)
        base = [{"role": "system", "content": prompts.WORK}, {"role": "user", "content": self.task_message(catalog)}]
        groups = []
        text, groups, finished = await self.loop(base, groups, "work", on_final=lambda _t: self.gate())
        if not finished:
            problems = await self.gate()
            missing = [p for p in problems if "missing" in p or "Call `register`" in p]
            if missing or not self.contract:
                self.phase_deadline = self.usable_end()
                self.token_cap = self.cfg.token_budget
                self.repeats.clear()
                text, groups, finished = await self.loop(base, groups, "work", on_final=lambda _t: self.gate())
        if text:
            self.final_text = text
        return base, groups, finished

    async def verify(self, share_end):
        self.phase = "verify"
        self.phase_deadline = self.b.start + (self.usable_end() - self.b.start) * share_end
        self.token_cap = int(self.cfg.token_budget * share_end)
        before = await self.snapshot("pre_verify")
        brief = "TASK (verbatim):\n%s\n\nWorkdir: %s\n\n%s\n\nAuthor's final message:\n%s" % (
            self.b.task.get("instruction") or "", self.b.workdir, self.state_text(), clip(self.final_text, 12000))
        base = [{"role": "system", "content": prompts.VERIFY}, {"role": "user", "content": brief}]
        self.verify_exec = before is not None
        validated = self.verified.copy()
        try:
            text, _, finished = await self.loop(base, [], "verify", max_nudges=0)
        finally:
            self.verify_exec = False
            if before is not None and not self.b.cancelled.is_set():
                try:
                    changed = await self.hashes() != before
                except Cancelled:
                    raise
                except Exception:
                    changed = True
                if changed:
                    self.note("verify_modified_files")
                    await self.restore("pre_verify", before)
            self.verified = validated
        report = parse_verdict(text)
        self.note("verdict", verdict=report.get("verdict"), defects=len(report.get("defects") or []), finished=finished)
        return report

    async def repair(self, base, groups, report):
        self.phase = "repair"
        self.phase_deadline = self.usable_end()
        self.token_cap = self.cfg.token_budget
        before = await self.snapshot("pre_repair")
        if self.snap_paths() and before is None:
            self.note("repair_skipped", reason="no usable snapshot")
            return False
        # Keep the author's state paired with the original files on rollback.
        original = copy.deepcopy((self.contract, self.requirements, self.verified,
                                  self.final_text, self.partial, self.summary, self.cell_checks))
        good_before = set(self.verified).intersection(before or {})
        findings = dump(report.get("defects") or [])[:12000]
        groups = groups + [[{"role": "user", "content": prompts.REPAIR + findings}, {"role": "assistant", "content": "I will re-check each finding against the evidence and fix the confirmed defects."}]]
        committed = False
        try:
            text, groups, finished = await self.loop(base, groups, "repair", on_final=lambda _t: self.gate())
            broken = [p for p in sorted(good_before) if not (await self.validate(p)).get("ok")]
            if broken:
                self.note("repair_broke_files", files=broken)
            if broken or not finished:
                return False
            if text:
                self.final_text = text
            committed = True
            return True
        finally:
            if not committed and before is not None and not self.b.cancelled.is_set():
                (self.contract, self.requirements, validated,
                 self.final_text, self.partial, self.summary, self.cell_checks) = original
                await self.restore("pre_repair", before)
                self.verified = validated

    async def solve(self):
        if self.cfg.survey:
            await self.survey()
        if self.cfg.toolkit:
            await self.install_toolkit()
        catalog = await self.prepare_mcp() if self.sessions else ""
        verify = self.cfg.verify and self.b.limit >= 300
        share = self.cfg.work_share if verify else 1.0
        base, groups, finished = await self.work(catalog, share)
        if not verify or not self.contract or self.contract.get("answer_only"):
            return
        problems = await self.gate()
        if any("missing" in p for p in problems):
            return
        rounds = 0
        while rounds < self.cfg.rounds and not self.b.cancelled.is_set():
            rounds += 1
            end = min(0.95, share + self.cfg.verify_share * rounds)
            if (self.usable_end() - self.b.clock()) < 300:
                break
            report = await self.verify(end)
            serious = [d for d in report.get("defects") or [] if str(d.get("severity", "")).lower() in ("critical", "major")]
            if report.get("verdict") != "defects" or not serious:
                break
            if self.usable_end() - self.b.clock() < 240:
                break
            if not await self.repair(base, groups, report):
                break

    async def wrap_up(self):
        """Ask for a final message without tools when work ended without one."""
        if self.final_text.strip():
            return
        if self.b.remaining() < 40 or self.b.cancelled.is_set():
            return
        messages = [
            {"role": "system", "content": prompts.WORK},
            {"role": "user", "content": self.task_message("") + "\n\nProgress so far:\n" + self.state_text() + "\n" + clip(self.summary, 8000) + "\n" + clip(self.final_text or self.last_text, 4000)},
            {"role": "user", "content": prompts.WRAP_UP},
        ]
        try:
            msg, _, _ = await self.call_model(messages, None, self.b.deadline - 15)
            if msg.get("content"):
                self.final_text = msg["content"]
        except Exception as e:
            self.note("wrap_up_failed", error=str(e)[:200])

    def final_message(self):
        text = (self.final_text or "").strip()
        if not text:
            text = self.summary.strip() or "The task ended before a final summary was written."
        files = [p for p in self.verified if p not in text]
        if files:
            text += "\n\nDeliverables written: " + ", ".join(files)
        return text

    def stats(self):
        return {
            "turns": self.turns, "tokens": self.tokens, "input": self.inputs, "output": self.outputs, "cached": self.cached,
            "elapsed_s": round(self.b.elapsed(), 1), "tools": self.tool_counts, "model_calls": getattr(self.model, "calls", 0),
            "model_retries": getattr(self.model, "retries", 0), "verified": sorted(self.verified), "events": self.events[-60:],
        }


def parse_verdict(text):
    text = text or ""
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict):
                defects = data.setdefault("defects", [])
                if isinstance(defects, list) and all(isinstance(d, dict) for d in defects):
                    return data
        except ValueError:
            pass
    low = text.lower()
    if re.fullmatch(r"(?:pass[.: -]*)?no (?:critical |major )?defects(?: found)?[.!]?", low.strip()):
        return {"verdict": "pass", "defects": []}
    if "critical" in low or "defect" in low:
        return {"verdict": "defects", "defects": [{"severity": "major", "location": "see report", "evidence": clip(text, 4000), "fix": "see report"}]}
    return {"verdict": "unparsed" if text else "none", "defects": []}


def _shq(s):
    return "'" + s.replace("'", "'\"'\"'") + "'"


async def handle(ws, model_factory=None, config=None):
    """Serve one task connection end to end."""
    bridge = None
    model = None
    receiver = worker = None
    try:
        raw = await asyncio.wait_for(ws.recv(), 60)
        task = json.loads(raw)
        if not isinstance(task, dict) or task.get("type") != "task":
            await ws.send(dump({"type": "error", "message": "expected a task message"}))
            return
        bridge = Bridge(ws, task)
        model = (model_factory or llm.Model)()
        agent = Agent(bridge, model, config)
        receiver = asyncio.create_task(bridge.receive())
        worker = asyncio.create_task(agent.solve())
        stop = asyncio.create_task(bridge.cancelled.wait())
        await asyncio.wait({worker, stop}, timeout=max(1, bridge.remaining() - 8), return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            agent.note("stopped", cancelled=bridge.cancelled.is_set())
        else:
            exc = worker.exception()
            if exc is not None and not isinstance(exc, Cancelled):
                agent.note("error", error=type(exc).__name__ + ": " + str(exc)[:300])
            if not bridge.cancelled.is_set():
                await agent.wrap_up()
        await bridge.log("veritas_stats " + dump(agent.stats()))
        await bridge.done(agent.final_message())
    except Exception as e:
        if bridge is not None and not bridge.done_sent:
            try:
                await bridge.done("The harness stopped early (%s). Deliverables already written remain in place." % type(e).__name__)
            except Exception:
                pass
    finally:
        for t in (worker, receiver):
            if t is not None:
                t.cancel()
        await asyncio.gather(*(t for t in (worker, receiver) if t is not None), return_exceptions=True)
        if model is not None:
            await model.close()
