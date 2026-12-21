# Experiment plan — not results

## Hypotheses

- A separate reviewer improves completion and numerical correctness compared with a single-phase agent, especially when its context is reset and it inspects source evidence.
- Reducing verbose tool output and using rolling memory reduces cost without losing important constraints.
- Early complete artifacts plus timeout-aware termination reduce zero-score outcomes.

## Pilot and selection

Pick six to eight authorized dev tasks spanning the four disciplines, both automated and rubric grading, and file-based and MCP-based work. Choose the pilot before observing outcomes. Avoid task-ID-specific logic. Use the same task set, dataset revision, judge, and evaluation settings for each pilot configuration. Keep the other tasks for confirmation; do not inspect grader code to design the harness. Score official results only. Keep all trial runs and report failures, including zeros, without silently dropping them.

| ID | Model | Audit | Token cap |
|---|---|---:|---:|
| A | Gemini 4 Neon | off | 750000 |
| B | Gemini 4 Neon | on | 250000 |
| C | Gemini 4 Neon | on | 500000 |
| D | Gemini 4 Neon | on | 750000 |
| E | Claude Opus 5.5 | on | 750000 |
| F | Gemini 4 Hydrogen | on | 500000 |

Change `model_api`, `VERITAS_AUDIT` and `VERITAS_TOKEN_BUDGET` in submission.yaml in separate Git worktrees/repositories. Commit each configuration before calling the official runner. Confirm model availability first. The code currently uses reported cumulative prompt+completion tokens as the budget proxy, not dollars; compare actual costs, not caps. Do not claim a strict spend ceiling. Include the official Hermes/Neon baseline if budget permits, with the same conditions. Run the most promising two model-family variants on all 29 dev tasks, and multiple cost budgets if affordable. Prefer repeat runs for closely ranked finalists.

## Analyze actual runs

Export a CSV of measured results (one row per task per run, including zero scores). `analysis.py` expects columns `variant,model,task,discipline,run,score,cost_usd`. Cost must be measured/estimated consistently according to the official model pricing; record cache treatment and do not silently substitute zero for missing data. `python analysis.py measurements.csv --out analysis` creates summary CSV and SVG cost/failure plots; matplotlib is needed outside the runtime harness. No synthetic scores are provided. An additional independent engineering review is needed for the writeup; document one task with a licensed engineer's comparison when available, without inventing credentials or using hidden graders to solve tasks.

Selection: maximize mean dev score among non-dominated candidates; consider paired task deltas, failure count, runtime, score uncertainty, and price sensitivity. The benchmark's best published dev baseline is 0.599; the best published hidden benchmark score observed was 0.525. These are references, not results for Veritas. Proposed stretch target: >0.60 dev while competitive in cost; unknown until evaluated. Never claim hidden performance based on extrapolation.

## Writeup outline (under 2,000 words; verify Kaggle instructions)

1. Findings first: measured scores/costs, key ablation, final configuration.
2. Architecture: original task → author → early deliverables → independent reviewer → repaired deliverables → done. Include the diagram.
3. Failure analysis: all dev tasks, error taxonomy, concrete examples and negative findings. Separate tool failures, incorrect reasoning, missing files, and budget failures.
4. Engineering reasoning: one genuine, cited comparison to an engineer's independent solution. Discuss assumptions, units, constraints, and verification.
5. Cross-model generalizability: full-set comparison of at least two model families. Include task counts, variability, settings and failure rates.
6. Efficiency and scaling: cost-score graph, tested budgets, observed plateau if any, and Pareto selection. Do not fabricate a plateau.
7. Reproduction: exact commit, dataset revision, judge, model, commands, artifacts, known limitations.

Final packaging: add a cover image and required figures, add GitHub project link with exact SHA according to Kaggle form, satisfy licensing rules, verify official `kit check` and `kit artifacts`, and submit before Jan 5, 2027 23:59 UTC (confirm on Kaggle). Never publish gated source data or private task contents contrary to dataset conditions.
