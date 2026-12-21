"""Run paired ablations of the harness on the public dev set with the official runner.

Each variant is a git ref plus overrides for submission.yaml (model, env). The
variant is materialised in its own detached worktree under runs/worktrees/,
the overrides are committed there (local, never pushed), and the kit's
`eval/run.py` is invoked with a dedicated --out folder. Every finished run,
including failures, is appended to the experiment ledger.

Usage:
  python research/ablate.py --kit /path/to/ple --variants prod,no_verify \
      --tasks id1,id2 --trials 1 --env-file /path/outside/repo/local.env

Variants live in research/variants.json. Nothing here spends money by itself:
the model calls go wherever MODEL_PROXY_URL in the env file points.
"""

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "research"))
import ledger  # noqa: E402


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def render_submission(base_text, model=None, env=None):
    """Returns submission.yaml text with model_api replaced and env merged over the base env block."""
    out, base_env, in_env = [], {}, False
    for line in base_text.splitlines():
        if in_env:
            if line.startswith((" ", "\t")):
                k, _, v = line.strip().partition(":")
                base_env[k.strip()] = v.strip().strip('"').strip("'")
                continue
            in_env = False
        if line.startswith("env:"):
            in_env = True
            continue
        if model and line.startswith("model_api:"):
            line = "model_api: " + model
        out.append(line)
    merged = dict(base_env, **{k: str(v) for k, v in (env or {}).items()})
    if merged:
        out.append("env:")
        for k, v in sorted(merged.items()):
            out.append('  %s: "%s"' % (k, v.replace('"', "")))
    return "\n".join(out) + "\n"


def prepare(name, spec):
    ref = spec.get("ref", "HEAD")
    sub = spec.get("subdir", "")
    wt = ROOT / "runs" / "worktrees" / name
    if wt.exists():
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=ROOT, capture_output=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(wt), ref)
    entry = wt / sub if sub else wt
    yaml_path = entry / "submission.yaml"
    base = yaml_path.read_text()
    if spec.get("model") or spec.get("env"):
        text = render_submission(base, spec.get("model"), spec.get("env"))
        yaml_path.write_text(text)
        git("add", "-A", cwd=wt)
        git("-c", "user.name=ablate", "-c", "user.email=ablate@local", "commit", "-qm", "ablation variant " + name, cwd=wt)
    return wt, entry, git("rev-parse", "HEAD", cwd=wt), git("rev-parse", ref)


def run_variant(name, spec, a):
    wt, entry, sha, base_sha = prepare(name, spec)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    out = ROOT / "runs" / ("%s-%s" % (name, stamp))
    cmd = ["uv", "run", "python", "eval/run.py", str(entry), "--out", str(out), "--no-export"]
    if a.tasks:
        cmd += ["--tasks", a.tasks]
    if a.trials:
        cmd += ["--trials", str(a.trials)]
    if a.env_file:
        cmd += ["--env-file", a.env_file]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=a.kit)
    wall = time.time() - t0
    results = out / "results.json"
    record = ledger.from_results(results) if results.exists() else {"score": None, "tasks": []}
    record.update(
        variant=name,
        ref=spec.get("ref", "HEAD"),
        commit=base_sha,
        variant_commit=sha,
        config={"model": spec.get("model"), "env": spec.get("env"), "subdir": spec.get("subdir", "")},
        task_set=a.tasks or "all-dev",
        trials=a.trials or 1,
        runner_exit=proc.returncode,
        wall_sec=round(wall, 1),
        out=str(out.relative_to(ROOT)),
        note=spec.get("note", ""),
    )
    ledger.append(record)
    return record


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kit", required=True, help="checkout of the official PLE kit")
    ap.add_argument("--variants", required=True, help="comma-separated names from research/variants.json")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--trials", type=int, default=0)
    ap.add_argument("--env-file", default="")
    ap.add_argument("--dry-run", action="store_true", help="prepare worktrees only")
    a = ap.parse_args()
    variants = json.loads((ROOT / "research" / "variants.json").read_text())
    for name in a.variants.split(","):
        spec = variants[name]
        if a.dry_run:
            wt, entry, sha, base = prepare(name, spec)
            print(name, entry, sha)
            print((entry / "submission.yaml").read_text())
            continue
        rec = run_variant(name, spec, a)
        print(json.dumps({k: rec.get(k) for k in ("variant", "score", "runner_exit", "out")}))


if __name__ == "__main__":
    main()
