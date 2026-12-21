"""Writeup figures.

  python research/figures.py architecture     -> docs/figures/architecture.png
  python research/figures.py score-cost       -> docs/figures/score_vs_cost.png   (needs ledger rows)
  python research/figures.py failures         -> docs/figures/failures.png        (needs ledger rows)

The two data figures read only research/ledger.jsonl, which is filled from the
official runner's results.json. With no rows they refuse to draw anything so
that no figure can show invented numbers. Requires matplotlib (dev only).
"""

import collections
import pathlib
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "research"))
import ledger  # noqa: E402

OUT = ROOT / "docs" / "figures"


def box(ax, x, y, w, h, title, lines, color):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.04", fc=color, ec="#1f2937", lw=1.2))
    ax.text(x + w / 2, y + h - 0.12, title, ha="center", va="top", fontsize=10.5, weight="bold", color="#111827")
    ax.text(x + w / 2, y + h - 0.42, "\n".join(lines), ha="center", va="top", fontsize=8.2, color="#1f2937", linespacing=1.35)


def arrow(ax, a, b, text="", rad=0.0):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=13, lw=1.3, color="#374151", connectionstyle="arc3,rad=%s" % rad))
    if text:
        ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + 0.08, text, ha="center", fontsize=7.6, color="#374151", style="italic")


def architecture():
    fig, ax = plt.subplots(figsize=(12, 6.4), dpi=160)
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 6.4)
    ax.axis("off")
    ax.text(6, 6.25, "Veritas harness: phased agent loop with evidence-gated completion", ha="center", fontsize=13, weight="bold")
    box(ax, 0.2, 3.4, 2.4, 2.4, "Evaluator", ["protocol v1 WebSocket", "task: instruction, workdir,", "limits, MCP servers", "exec / read / write / http", "cancel -> done in 10 s"], "#e5e7eb")
    box(ax, 3.1, 3.4, 2.6, 2.4, "bridge.py", ["request ids, <= 8 in flight", "chunked large reads/writes", "timeouts, cancellation", "bounded output", "MCP client (Streamable HTTP)"], "#dbeafe")
    box(ax, 6.2, 0.3, 3.0, 5.5, "harness.py phases", ["1 survey: inventory + document digest", "2 plan: requirements ledger", "3 work: tools + vt toolkit", "4 gate: deliverables exist,", "   validate, requirements met", "5 verify: fresh-context audit", "   (read-only) -> repair", "   (snapshot, rollback if worse)", "6 final message", "", "budgets: wall time, tokens, turns", "checkpoints, repeat-action block,", "deadline wrap-up, cancel -> done"], "#dcfce7")
    box(ax, 9.7, 3.4, 2.1, 2.4, "llm.py", ["OpenAI-compatible", "streaming, retries", "400 adaptation", "context compaction", "Gemini signatures"], "#fef3c7")
    box(ax, 9.7, 0.3, 2.1, 2.3, "model proxy", ["google-cloud/<id>", "(Gemini 4 Neon", " by default)"], "#f3f4f6")
    box(ax, 3.1, 0.3, 2.6, 2.3, "docs_local.py", ["host-side reading:", "PDF text / words / crops", "(rotation-aware), xlsx,", "docx, pptx, IFC, images"], "#ede9fe")
    box(ax, 0.2, 0.3, 2.4, 2.3, "vt toolkit", ["runs in task container", "stdlib only, py3.8+", "units, LP/MILP, solvers,", "routing, clashes, xlsx,", "docx/pdf/IFC, validate"], "#fce7f3")
    arrow(ax, (2.6, 4.6), (3.1, 4.6))
    arrow(ax, (5.7, 4.6), (6.2, 4.6))
    arrow(ax, (9.2, 4.6), (9.7, 4.6))
    arrow(ax, (10.75, 3.4), (10.75, 2.6))
    arrow(ax, (6.2, 1.45), (5.7, 1.45))
    arrow(ax, (1.4, 3.4), (1.4, 2.6))
    ax.text(1.5, 3.0, "exec", fontsize=7.6, style="italic", color="#374151")
    fig.savefig(OUT / "architecture.png", bbox_inches="tight")
    print("wrote", OUT / "architecture.png")


def need_rows():
    rows = [r for r in ledger.load() if r.get("score") is not None]
    if not rows:
        sys.exit("no official-runner results in research/ledger.jsonl; refusing to draw a data figure")
    return rows


def score_cost():
    rows = need_rows()
    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=160)
    for r in rows:
        tok = r.get("tokens") or {}
        x = r.get("cost_usd") if r.get("cost_usd") is not None else (tok.get("input", 0) + tok.get("output", 0)) / 1e6
        ax.scatter(x, r["score"], s=40)
        ax.annotate(r.get("variant", "?"), (x, r["score"]), fontsize=7, xytext=(4, 3), textcoords="offset points")
    uses_cost = all(r.get("cost_usd") is not None for r in rows)
    ax.set_xlabel("cost per dev run (USD)" if uses_cost else "total tokens per dev run (millions)")
    ax.set_ylabel("mean dev score (official runner)")
    ax.grid(alpha=0.3)
    fig.savefig(OUT / "score_vs_cost.png", bbox_inches="tight")
    print("wrote", OUT / "score_vs_cost.png")


def failures():
    rows = need_rows()
    r = rows[-1] if len(sys.argv) < 3 else next(x for x in rows if x.get("variant") == sys.argv[2])
    buckets = collections.Counter()
    for t in r.get("tasks", []):
        if t.get("kind") != "ok":
            buckets[t.get("kind") or "unknown"] += 1
        elif (t.get("score") or 0) >= 0.999:
            buckets["full credit"] += 1
        elif (t.get("score") or 0) > 0:
            buckets["partial credit"] += 1
        else:
            buckets["zero score"] += 1
    fig, ax = plt.subplots(figsize=(7, 4), dpi=160)
    names = list(buckets)
    ax.barh(names, [buckets[n] for n in names], color="#60a5fa")
    ax.set_xlabel("dev tasks")
    ax.set_title("Dev outcome breakdown: %s @ %s" % (r.get("variant"), (r.get("commit") or "")[:10]), fontsize=10)
    fig.savefig(OUT / "failures.png", bbox_inches="tight")
    print("wrote", OUT / "failures.png")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    {"architecture": architecture, "score-cost": score_cost, "failures": failures}[sys.argv[1]]()
