"""Runs the whole offline regression suite and writes a machine-readable summary.

  python tests/run_regression.py [--quick] [--out research/regression.json]

Suites: vt self-test on the current interpreter (and on Python 3.8 if found,
which approximates old task-container interpreters), toolkit randomized and
metamorphic tests, research-tool tests, and (unless --quick) the end-to-end
protocol tests over real TCP with the mock model, evaluator and MCP server.
No network access or credentials are used.
"""

import argparse
import glob
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent


def run(name, cmd, env=None, cwd=ROOT):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, env=dict(os.environ, **(env or {})), capture_output=True, text=True)
    tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
    res = {"suite": name, "ok": p.returncode == 0, "exit": p.returncode, "seconds": round(time.time() - t0, 1), "tail": tail}
    print(("PASS " if res["ok"] else "FAIL ") + name + " (%.1fs)" % res["seconds"], flush=True)
    if not res["ok"]:
        print("\n".join(tail))
    return res


def unittest_counts(lines):
    for l in lines:
        if l.startswith("Ran "):
            return int(l.split()[1])
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    py = sys.executable
    results = [run("vt selftest (%s)" % sys.version.split()[0], [py, "vt/vt.py", "selftest"])]
    py38 = sorted(glob.glob(os.path.expanduser("~/.local/share/uv/python/cpython-3.8*/bin/python3.8")))
    if py38:
        results.append(run("vt selftest (python3.8)", [py38[-1], "vt/vt.py", "selftest"]))
    counts = "/tmp/vt_counts.json"
    results.append(run("toolkit randomized/metamorphic", [py, "-m", "unittest", "test_toolkit_random"], {"VT_COUNTS_OUT": counts}, ROOT / "tests"))
    results.append(run("dxf/eml cross-check (ezdxf if installed)", [py, "-m", "unittest", "test_dxf_crosscheck"], None, ROOT / "tests"))
    results.append(run("research tools", [py, "-m", "unittest", "test_research_tools"], None, ROOT / "tests"))
    results.append(run("harness guardrails", [py, "-m", "unittest", "test_guardrails"], None, ROOT / "tests"))
    results.append(run("model retry hints / quota", [py, "-m", "unittest", "test_llm_quota"], None, ROOT / "tests"))
    results.append(run("csv/markdown/zip deliverable checks", [py, "-m", "unittest", "test_formats"], None, ROOT / "tests"))
    if not a.quick:
        results.append(run("end-to-end protocol (real TCP)", [py, "-m", "unittest", "test_e2e"], None, ROOT / "tests"))
    for r in results:
        r["tests"] = unittest_counts(r["tail"]) if "selftest" not in r["suite"] else 1
    summary = {
        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        "dirty": bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()),
        "python": sys.version.split()[0],
        "suites": results,
        "randomized_case_checks": json.loads(pathlib.Path(counts).read_text()) if os.path.exists(counts) else None,
        "all_ok": all(r["ok"] for r in results),
    }
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(summary, indent=2) + "\n")
    print("ALL OK" if summary["all_ok"] else "FAILURES")
    sys.exit(0 if summary["all_ok"] else 1)


if __name__ == "__main__":
    main()
