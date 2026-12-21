"""Append-only experiment ledger (research/ledger.jsonl) and its EXPERIMENTS.md rendering.

Records are only created from files written by the official runner
(eval/run.py results.json) or by this repository's own test suites; nothing
is entered by hand except the `decision` field.

  python research/ledger.py render            # rewrite the generated table in EXPERIMENTS.md
  python research/ledger.py add-results PATH  # record an existing results.json
  python research/ledger.py paired A B        # per-task paired comparison of two ledger rows
"""

import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
LEDGER = ROOT / "research" / "ledger.jsonl"
BEGIN, END = "<!-- ledger:begin -->", "<!-- ledger:end -->"


def from_results(path):
    data = json.loads(pathlib.Path(path).read_text())
    tasks, tin, tcache, tout, secs, failures = [], 0, 0, 0, 0.0, []
    for t in data.get("tasks", []):
        tok = t.get("tokens") or {}
        tin += int(tok.get("input") or 0)
        tcache += int(tok.get("cache") or 0)
        tout += int(tok.get("output") or 0)
        secs += float(t.get("seconds") or 0)
        tasks.append({"id": t.get("id"), "score": t.get("score"), "measured": t.get("measured"), "kind": t.get("kind"), "status": t.get("status"), "seconds": t.get("seconds"), "tokens": tok})
        # kind "ok" = graded without exception; "harness" = graded but the agent raised (e.g. timeout);
        # anything else is unmeasured (evaluator, grader, not started, no reward ...)
        if t.get("kind") != "ok":
            failures.append({"id": t.get("id"), "kind": t.get("kind"), "status": t.get("status")})
    return {
        "eval_date": data.get("date"),
        "model": data.get("model"),
        "judge_model": data.get("judge_model"),
        "tasks_revision": (data.get("tasks_record") or {}).get("revision") if isinstance(data.get("tasks_record"), dict) else None,
        "score": data.get("score"),
        "complete": data.get("complete"),
        "unmeasured": data.get("unmeasured"),
        "tokens": {"input": tin, "cached": tcache, "output": tout},
        "task_seconds": round(secs, 1),
        "cost_usd": None,
        "failures": failures,
        "tasks": tasks,
        "results_path": str(path),
    }


def append(record):
    record.setdefault("recorded_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    record.setdefault("decision", "")
    record.setdefault("evaluation_version", kit_version())
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with open(LEDGER, "a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def kit_version():
    kit = ROOT.parent / "ple"
    for cand in (kit, pathlib.Path("/tmp/ple")):
        if (cand / ".git").exists():
            try:
                return "ple-kit@" + subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=cand, capture_output=True, text=True).stdout.strip()
            except OSError:
                pass
    return None


def load():
    if not LEDGER.exists():
        return []
    return [json.loads(l) for l in LEDGER.read_text().splitlines() if l.strip()]


def fmt(v, nd=3):
    if v is None:
        return "-"
    if isinstance(v, float):
        return ("%." + str(nd) + "f") % v
    return str(v)


def render():
    rows = load()
    head = "| # | recorded (UTC) | variant | commit | model | task set | eval | score | complete | runtime s | tokens in/out | cost | failures | decision |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    body = ""
    for i, r in enumerate(rows, 1):
        tok = r.get("tokens") or {}
        body += "| %d | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s/%s | %s | %d | %s |\n" % (
            i, r.get("recorded_at", ""), r.get("variant", ""), (r.get("commit") or "")[:10], r.get("model") or "-",
            r.get("task_set", ""), r.get("evaluation_version") or "-", fmt(r.get("score")), fmt(r.get("complete")),
            fmt(r.get("wall_sec") or r.get("task_seconds")), tok.get("input", "-"), tok.get("output", "-"),
            fmt(r.get("cost_usd")), len(r.get("failures") or []), r.get("decision") or "",
        )
    table = head + (body or "| - | no official-runner experiments recorded yet | | | | | | | | | | | | |\n")
    md = ROOT / "EXPERIMENTS.md"
    text = md.read_text() if md.exists() else "# Experiments\n\n%s\n%s\n" % (BEGIN, END)
    pre, _, rest = text.partition(BEGIN)
    _, _, post = rest.partition(END)
    md.write_text(pre + BEGIN + "\n" + table + END + post)


def paired(a, b):
    rows = load()
    ra, rb = rows[int(a) - 1], rows[int(b) - 1]
    sa = {t["id"]: t["score"] for t in ra.get("tasks", []) if t.get("measured")}
    sb = {t["id"]: t["score"] for t in rb.get("tasks", []) if t.get("measured")}
    common = sorted(set(sa) & set(sb))
    diffs = [sb[k] - sa[k] for k in common]
    wins = sum(d > 0 for d in diffs)
    losses = sum(d < 0 for d in diffs)
    n = len(diffs)
    mean = sum(diffs) / n if n else 0.0
    # exact two-sided sign test on non-tied pairs
    from math import comb
    m = wins + losses
    k = min(wins, losses)
    p = min(1.0, 2 * sum(comb(m, i) for i in range(k + 1)) / 2 ** m) if m else 1.0
    return {"pairs": n, "mean_diff": mean, "wins": wins, "losses": losses, "ties": n - m, "sign_test_p": p, "per_task": dict(zip(common, diffs))}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "render"
    if cmd == "render":
        render()
    elif cmd == "add-results":
        rec = from_results(sys.argv[2])
        rec.update(variant=sys.argv[3] if len(sys.argv) > 3 else "manual", commit=subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
        append(rec)
        render()
    elif cmd == "paired":
        print(json.dumps(paired(sys.argv[2], sys.argv[3]), indent=2))
