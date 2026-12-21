# Veritas: evidence-gated engineering agent for PLE (DRAFT)

> GitHub: `<repo URL>` · commit `<40-character SHA>` · model: `<exact model used for artifacts>`
>
> DRAFT. Every `[TBD: measured]` must be filled from `research/ledger.jsonl`
> (official `eval/run.py` results) or deleted. Nothing here is a result yet.
> Limit: 2,000 words.

## Summary

[TBD: measured] Dev score (mean of N trials on 29 tasks), cost per run, and
the one ablation that mattered most.

## Approach

Engineering tasks fail less often for lack of reasoning than for lack of
verification: a file that was never written, a unit that was never
converted, a constraint that was never checked. Veritas turns that into the
control loop (figure 1):

1. **Survey.** Inventory the workdir and digest documents (PDF text and word
   positions, drawing crops, spreadsheets, IFC models) before planning.
2. **Register.** The model declares exact deliverable paths and one
   requirement per constraint. Deliverables can be added, never removed.
3. **Work** with a stdlib-only toolkit run inside the task container: units
   and dimensional analysis, balance checks, LP/MILP and discrete selection,
   nonlinear solvers, graph routing, clearance and clash checks, spreadsheet
   writing with formula recalculation, DOCX/PDF writing, IFC parsing,
   checking and writing, and cross-document reconciliation by revision.
4. **Gate.** The harness refuses to finish while a deliverable is missing or
   invalid, or a requirement is still open.
5. **Verify.** A fresh-context checker with read-only tools audits the
   deliverables against the original instruction and source evidence.
6. **Repair, transactionally.** Files are snapshotted before repair and
   restored if validation gets worse.

Budgets are per phase (wall time, tokens, turns). The harness always sends
`done`, including on cancel and deadline.

## Reliability engineering

Measured with deterministic test doubles. These are tests of the harness,
not of model quality:

- 18 end-to-end tests over real TCP. They cover retryable 429/5xx, 400
  parameter adaptation, context overflow, malformed and truncated streams,
  Gemini thought signatures, cancel within the 10 s grace, deadline,
  evaluator disconnect, a 13 MB write with parallel reads, MCP sessions with
  paging and expiry, a read-only verifier, and rollback of a bad repair.
- 10,674 randomized and metamorphic checks of the toolkit against
  independent references (brute force, vertex enumeration, Floyd–Warshall,
  openpyxl, exact NIST unit factors).
- The official `kit check --cancel-test` passes every live stage.

## Results

[TBD: measured] Table: variant, model, dev score, tokens, cost, failures.
Figure 2: score vs cost (`research/figures.py score-cost`).

## Ablations

[TBD: measured] Paired per-task differences against `prod` for `no_verify`,
`no_toolkit`, `no_survey`, `no_gate`, `rounds2`, `compact_early`, and
budgets. Report wins/losses/ties and the sign-test p; no significance claim
below p < 0.05.

## Failure analysis

[TBD: measured] Figure 3 (`research/figures.py failures`), with concrete
examples. Categories: missing deliverable, invalid file, wrong number or
unit, unmet constraint, timeout, harness error.

## Generalization across models

[TBD: measured] At least two model families on all 29 tasks.

## Reproduction

```bash
uv run python -m kit check <repo>
uv run python eval/run.py <repo> --env-file local.env
```

Dataset revision `[TBD]`, judge `claude-opus-5-5`, kit commit `[TBD]`.

## Limitations

[TBD] Honest list, including anything unmeasured.
