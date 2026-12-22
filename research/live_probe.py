"""Live probes: run serve.py against a real OpenAI-compatible model on small
engineering tasks written for this repo (not benchmark tasks), through the
mock evaluator, and check the outputs programmatically.

These measure harness behavior with a real model (tool use, gating, latency,
tokens). They are not a proxy for the competition score.

    set -a; . ./.env; set +a
    /tmp/venv/bin/python research/live_probe.py --model gemini-helium \
        --base-url https://generativelanguage.googleapis.com/v1beta/openai
"""

import argparse
import asyncio
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "tests", "mocks"))
sys.path.insert(0, os.path.join(ROOT, "vt"))

from e2e_util import Serve  # noqa: E402
from mock_evaluator import run_task  # noqa: E402
import dxf as vdxf  # noqa: E402
import eml as veml  # noqa: E402


def near(a, b, rel=0.01):
    return a is not None and abs(float(a) - b) <= rel * abs(b)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        m = re.search(r"-?\d+(?:\.\d+)?", str(v or ""))
        return float(m.group(0)) if m else None


# ---------------------------------------------------------------- beam
BEAM = """A simply supported steel floor beam spans {span} m and carries a uniformly distributed factored load of {w} kN/m (self-weight included).

Produce, in the working directory {wd}:
1. `beam.xlsx` with a sheet named `Results` where B2 = maximum bending moment (kN*m), B3 = maximum shear (kN), B4 = required plastic section modulus Zpx (cm^3) for S355 steel with gamma_M0 = 1.0 (Zpx = M / fy). Put labels in column A.
2. `beam_memo.docx`: a one-page design memo stating the inputs, the three results with units, and the method.
Reply with a short summary when done."""


def beam_setup(wd):
    return {"span": 7.5, "w": 18.0}


def beam_check(wd, p):
    import openpyxl
    errs = []
    m = p["w"] * p["span"] ** 2 / 8
    v = p["w"] * p["span"] / 2
    z = m * 1e6 / 355 / 1e3
    try:
        ws = openpyxl.load_workbook(os.path.join(wd, "beam.xlsx"), data_only=True)["Results"]
        for cell, want in (("B2", m), ("B3", v), ("B4", z)):
            got = num(ws[cell].value)
            if not near(got, want):
                errs.append("%s=%r want %.3f" % (cell, ws[cell].value, want))
    except Exception as e:
        errs.append("beam.xlsx: %s" % e)
    try:
        with zipfile.ZipFile(os.path.join(wd, "beam_memo.docx")) as z_:
            doc = z_.read("word/document.xml").decode("utf8", "replace")
        text = re.sub(r"<[^>]+>", "", doc)
        if not re.search(r"126\.5|126,5", text):
            errs.append("memo lacks M=126.56")
    except Exception as e:
        errs.append("beam_memo.docx: %s" % e)
    return errs


# ---------------------------------------------------------------- dxf
PLAN = """The drawing `plan.dxf` in {wd} shows one rectangular room outline on layer WALLS (drawing units: metres).

Create `plan_annotated.dxf`: a copy of the drawing with a new layer `ANNOT` holding one TEXT entity, placed inside the room, that reads exactly `AREA = <value> m2` with the room's floor area to two decimals. Keep all existing entities unchanged. Also write `area.txt` containing only the area number. Reply with a short summary when done."""


def plan_setup(wd):
    w, h = 9.6, 6.25
    d = vdxf.new_drawing(units="m", layers={"WALLS": 7})
    pts = [(0, 0), (w, 0), (w, h), (0, h), (0, 0)]
    d.add([{"type": "LINE", "start": pts[i], "end": pts[i + 1], "layer": "WALLS"} for i in range(4)])
    d.save(os.path.join(wd, "plan.dxf"))
    return {"area": round(w * h, 2), "lines": 4}


def plan_check(wd, p):
    errs = []
    try:
        d = vdxf.load(os.path.join(wd, "plan_annotated.dxf"))
        problems = vdxf.check(d)
        if problems.get("errors") if isinstance(problems, dict) else problems:
            errs.append("dxf check: %s" % problems)
        if len(d.query("LINE", layer="WALLS")) != p["lines"]:
            errs.append("WALLS lines changed")
        texts = [e.text() for e in d.query("TEXT", layer="ANNOT")] + [e.text() for e in d.query("MTEXT", layer="ANNOT")]
        want = "AREA = %.2f m2" % p["area"]
        if want not in [t.strip() for t in texts]:
            errs.append("ANNOT texts %r want %r" % (texts, want))
    except Exception as e:
        errs.append("plan_annotated.dxf: %s" % e)
    try:
        got = num(open(os.path.join(wd, "area.txt")).read())
        if not near(got, p["area"], 0.001):
            errs.append("area.txt=%r" % got)
    except Exception as e:
        errs.append("area.txt: %s" % e)
    return errs


# ---------------------------------------------------------------- email
MAIL = """`request.eml` in {wd} is a client e-mail asking a question about a pump.

Write the reply as `reply.eml` (RFC 822 / MIME): To = the original sender, Subject = "Re: " + the original subject, In-Reply-To = the original Message-ID, and a plain-text body that answers the question with the number and its unit and shows the formula used. Reply with a short summary when done."""


def mail_setup(wd):
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"] = "Dana Ortiz <dana.ortiz@example.com>"
    m["To"] = "engineering@example.com"
    m["Subject"] = "Pump power check"
    m["Message-ID"] = "<probe-pump-1@example.com>"
    m.set_content("Hi,\n\nOur transfer pump moves 0.045 m3/s of water (density 1000 kg/m3) against a total head of 32 m. "
                  "The pump efficiency is 72 %. What shaft power should we expect, in kW?\n\nThanks,\nDana")
    open(os.path.join(wd, "request.eml"), "wb").write(bytes(m))
    return {"kw": 1000 * 9.81 * 0.045 * 32 / 0.72 / 1000}


def mail_check(wd, p):
    import email
    from email import policy
    errs = []
    try:
        m = email.message_from_bytes(open(os.path.join(wd, "reply.eml"), "rb").read(), policy=policy.default)
        if "dana.ortiz@example.com" not in (m["To"] or ""):
            errs.append("To=%r" % m["To"])
        if (m["Subject"] or "").strip() != "Re: Pump power check":
            errs.append("Subject=%r" % m["Subject"])
        if "<probe-pump-1@example.com>" not in (m["In-Reply-To"] or ""):
            errs.append("In-Reply-To=%r" % m["In-Reply-To"])
        part = m.get_body(("plain",))
        body = part.get_content() if part else ""
        vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", body)]
        if not any(near(v, p["kw"], 0.02) for v in vals):
            errs.append("body lacks %.2f kW" % p["kw"])
    except Exception as e:
        errs.append("reply.eml: %s" % e)
    return errs


PROBES = {
    "beam": (BEAM, beam_setup, beam_check),
    "plan": (PLAN, plan_setup, plan_check),
    "mail": (MAIL, mail_setup, mail_check),
}


async def one(name, a):
    text, setup, check = PROBES[name]
    wd = tempfile.mkdtemp(prefix="probe-%s-" % name)
    p = setup(wd)
    env = {"MODEL_API_KEY": os.environ["MODEL_API_KEY"], "VERITAS_RETRY_SCALE": "1",
           "VERITAS_TOKEN_BUDGET": str(a.budget), "VERITAS_MAX_TURNS": str(a.turns)}
    serve = Serve(a.base_url, model=a.model, env=env)
    t0 = time.time()
    try:
        await serve.ready()
        out = await run_task(serve.url, text.format(wd=wd, **p), wd, agent_timeout_sec=a.timeout,
                             wall_timeout=a.timeout + 120)
    finally:
        serve.stop()
    errs = check(wd, p)
    log = serve.output()
    rec = {
        "probe": name, "model": a.model, "pass": not errs, "errors": errs,
        "seconds": round(time.time() - t0, 1), "requests": len(out.requests),
        "final_message": (out.final_message or "")[:400], "error": out.error,
        "stats": out.stats(), "files": sorted(os.listdir(wd)),
        "retries": len(re.findall(r"retry", log, re.I)),
    }
    rec["logs"] = out.logs[-200:]
    rec["trace"] = out.requests
    if a.keep:
        rec["workdir"] = wd
    else:
        shutil.rmtree(wd, ignore_errors=True)
    return rec


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--probes", default=",".join(PROBES))
    ap.add_argument("--budget", type=int, default=1_000_000)
    ap.add_argument("--turns", type=int, default=60)
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "research", "live_probes"))
    a = ap.parse_args()
    if not os.environ.get("MODEL_API_KEY"):
        sys.exit("MODEL_API_KEY is not set (load the git-ignored .env)")
    os.makedirs(a.out, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = os.path.join(a.out, "%s-%s.json" % (a.model, stamp))
    results = []
    for name in a.probes.split(","):
        rec = await one(name, a)
        results.append(rec)
        with open(path, "w") as f:
            json.dump(results, f, indent=1)
        print(json.dumps({k: rec[k] for k in ("probe", "pass", "errors", "seconds", "requests")}), flush=True)
    print("wrote", path)


if __name__ == "__main__":
    asyncio.run(main())
