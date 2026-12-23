# Status

Last updated 2026-12-22 (ET). **Not competition-ready**: no official dev
run has been made, so `artifacts/` does not exist and no score is known.

## Done and verified

- Original Veritas 2.0 preserved at tag `veritas-2.0-original` (1ecbef9); its 24 unit tests pass.
- Entry restructured to the root layout the kit requires; Apache-2.0 LICENSE; pinned `requirements.txt`.
- Harness rewrite (`harness.py`, `bridge.py`, `llm.py`, `mcp_client.py`, `prompts.py`, `docs_local.py`).
- Engineering toolkit `vt/` (stdlib only, Python 3.8+): DXF read/query/edit/write and e-mail read/write (added 2026-12-21 after a deliverable-format census, D16), units, balance checks, LP/MILP/discrete selection, root/system solvers, geometry and clashes, graph routing, xlsx write and recalculation, docx/pptx/pdf writing and reading, IFC parse/check/clash/write, output validation, snapshots, cross-document reconciliation.
- Official `kit check --cancel-test` with a deterministic mock model: every live stage passes (submission.yaml, files, build, model, listen, smoke, mcp, cancel). `artifacts` is WARN (none yet).

## Regression suite (`python tests/run_regression.py`)

Run 2026-12-22 (ET). Machine-readable copy: `research/regression_last.json`.

| Suite | Tests | Result |
|---|---|---|
| vt self-test, Python 3.12.3 | 1 | pass |
| vt self-test, Python 3.8 | 1 | pass |
| Toolkit randomized/metamorphic, independent references | 28 tests, 10,674 case checks | pass |
| DXF and e-mail vs independent implementation (ezdxf, dev-only) and analytic sampling | 11 tests | pass |
| Research tools (ledger, ablation config) | 4 | pass |
| Harness guardrails | 11 | pass |
| Model retry hints and daily-quota stop | 4 | pass |
| CSV, Markdown, and zip-member checks | 7 | pass |
| End-to-end protocol over real TCP (mock model / evaluator / MCP) | 18 | pass |

No test fails. These tests check reliability and correctness of tools, not
engineering task performance.

## Reference baseline

The Pi on Claude Opus 5.5 template's committed `artifacts/manifest.json` records a mean dev reward of 0.4912 over 29 tasks (4 zeros). That is the organizers' run, not ours, and the bar to beat on dev.

## Blockers

1. **Free Helium quota is 20 requests per day.** The Google AI Studio key is only in git-ignored env files. Kit stages passed on `gemini/gemini-helium`, but the free tier then returned HTTP 429 (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`, limit 20). One engineering task needs more requests than that, so free Helium cannot produce a dev score. The owner chose to wait for the daily reset and to make no Neon, Gemma, or other paid calls.
2. **No competition-model run.** Gemini 4 Neon bills the owner's Google project. No Neon call has been made.
3. Dev tasks are downloaded (29 of 29) into the kit cache outside this repo, using the owner's Hugging Face token. The token is not committed. A mock-model environment probe of the real task containers is still building images.
4. GitHub: the entry is pushed to https://github.com/swilliams9772/ple on branch `cursor/veritas-111a` (public). Its `main` still holds the Pi template; submit from the Veritas branch only, after `artifacts/` exist.

## Next steps once authorized

1. Put credentials in an env file outside the repo (e.g. `../ple/local.env`).
2. Pilot `original` vs `prod`, then the ablations in EXPERIMENTS.md.
3. Freeze the production config, run `eval/run.py` on all 29 tasks with that commit, commit `artifacts/`, run `kit check` and `kit artifacts`.
4. Fill the writeup's measured sections and the two data figures.
