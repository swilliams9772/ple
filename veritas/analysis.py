"""Summarize REAL, user-exported evaluation results. Not used by the harness."""

import random
import argparse, csv, math, statistics, collections
from pathlib import Path


def load(path):
    rows = []
    seen = set()
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            for k in ("variant", "model", "task", "discipline", "run"):
                if not r[k].strip():
                    raise ValueError("Missing " + k)
            key = (r["variant"], r["task"], r["run"])
            if key in seen:
                raise ValueError("Duplicate trial " + str(key))
            seen.add(key)
            r["score"] = float(r["score"])
            r["cost_usd"] = float(r["cost_usd"])
            if not (
                math.isfinite(r["score"])
                and 0 <= r["score"] <= 1
                and math.isfinite(r["cost_usd"])
                and r["cost_usd"] >= 0
            ):
                raise ValueError("Invalid score or cost")
            rows.append(r)
    if not rows:
        raise ValueError("No measured trials")
    return rows


def summarize(rows):
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r["variant"]].append(r)
    result = []
    reference = None
    for k, g in sorted(groups.items()):
        if len({r["model"] for r in g}) != 1:
            raise ValueError("One model per variant required")
        tasks = {r["task"] for r in g}
        counts = collections.Counter(r["task"] for r in g)
        if len(set(counts.values())) != 1:
            raise ValueError("Unequal repeat count within variant " + k)
        if reference is None:
            reference = tasks
        if reference != tasks:
            raise ValueError("Variants must use identical tasks for a fair comparison")
        result.append(
            dict(
                variant=k,
                model=g[0]["model"],
                weighted_proxy=weighted(g),
                tasks=len(tasks),
                trials=len(g),
                score=statistics.mean(r["score"] for r in g),
                cost_usd=statistics.mean(r["cost_usd"] for r in g),
                zeros=sum(r["score"] == 0 for r in g),
            )
        )
    for a in result:
        a["pareto"] = not any(
            b["score"] >= a["score"]
            and b["cost_usd"] <= a["cost_usd"]
            and (b["score"] > a["score"] or b["cost_usd"] < a["cost_usd"])
            for b in result
        )
    return result


def paired(rows):
    groups = collections.defaultdict(dict)
    for r in rows:
        groups[r["variant"]][r["task"], r["run"]] = float(r["score"])
    ref = sorted(groups)[0]
    for variant in sorted(groups)[1:]:
        if groups[variant].keys() != groups[ref].keys():
            raise ValueError("Match task/run pairs across variants")
        by_task = collections.defaultdict(list)
        for (t, r), s in groups[variant].items():
            by_task[t].append(s - groups[ref][t, r])
        delta = [statistics.mean(by_task[t]) for t in sorted(by_task)]
        rng = random.Random(42)
        samples = sorted(
            statistics.mean(rng.choices(delta, k=len(delta))) for _ in range(2000)
        )
        yield [
            ref,
            variant,
            len(delta),
            statistics.mean(delta),
            samples[49],
            samples[1949],
        ]


def weighted(rows):
    weights = {"mechanical": 23, "electrical": 18, "civil": 9, "structural": 6}
    d = collections.defaultdict(list)
    for r in rows:
        d[r["discipline"].lower().strip().removesuffix(" engineering")].append(
            r["score"]
        )
    if set(d) != set(weights):
        return ""
    return sum(statistics.mean(d[k]) * v for k, v in weights.items()) / 56


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv")
    p.add_argument("--out", default="analysis")
    p.add_argument("--tables-only", action="store_true")
    args = p.parse_args()
    rows = load(args.csv)
    summary = summarize(rows)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "summary.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0]))
        w.writeheader()
        w.writerows(summary)
    with (out / "paired.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["reference", "variant", "tasks", "delta", "bootstrap_lo", "bootstrap_hi"]
        )
        w.writerows(paired(rows))
    if args.tables_only:
        return
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 5))
    for r in summary:
        ax.scatter(r["cost_usd"], r["score"], marker="o" if r["pareto"] else "x")
        ax.annotate(
            r["variant"],
            (r["cost_usd"], r["score"]),
            xytext=(4, 4),
            textcoords="offset points",
        )
    ax.set(
        xlabel="Mean measured cost per task (USD)",
        ylabel="Mean dev reward",
        ylim=(0, 1),
        title="Measured score–cost trade-off",
    )
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(out / "score_cost.svg")
    plt.close(fig)
    tasks = sorted({r["task"] for r in rows})
    variants = sorted({r["variant"] for r in rows})
    lookup = collections.defaultdict(list)
    for r in rows:
        lookup[(r["variant"], r["task"])].append(r["score"])
    fig, ax = plt.subplots(
        figsize=(max(8, len(tasks) * 0.35), max(3, len(variants) * 0.6))
    )
    im = ax.imshow(
        [[statistics.mean(lookup[(v, t)]) for t in tasks] for v in variants],
        vmin=0,
        vmax=1,
        aspect="auto",
    )
    ax.set_xticks(range(len(tasks)), tasks, rotation=65, ha="right")
    ax.set_yticks(range(len(variants)), variants)
    fig.colorbar(im, ax=ax, label="Mean dev reward")
    fig.tight_layout()
    fig.savefig(out / "task_scores.svg")
    plt.close(fig)


if __name__ == "__main__":
    main()
