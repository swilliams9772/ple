# Submission checklist

Deadline: 2027-01-05 23:59 UTC (6:59 PM ET). Nothing is submitted or
published without the project owner's explicit go-ahead.

## Entry (repository root)

- [x] `submission.yaml` with a google-cloud model (`google-cloud/gemini-4-neon`)
- [x] `serve.py`, `harness.py` and supporting modules at the root
- [x] `LICENSE` (Apache-2.0)
- [x] Pinned `requirements.txt`; reproducible install (`uv venv` + `uv pip install -r`, then `compileall`)
- [x] No credentials in the repo (kit `files` key scan passes)
- [x] No dev task ids or hidden-task logic in the code (grep of the 29 dev ids: no match)
- [x] The agent cannot read graders, references or the repo's own dev files: only `vt/*.py` is uploaded to the task container; documents are parsed from bytes read through the protocol
- [x] Local `kit check --cancel-test` passes all live stages (with a mock model)
- [ ] `kit check` with the **real** model proxy (needs credentials)
- [ ] Production configuration frozen from measured ablations (EXPERIMENTS.md)
- [ ] Official `uv run python eval/run.py <entry> --env-file <outside-repo env>` on all 29 dev tasks with the declared model, at the frozen harness commit
- [ ] `artifacts/` committed with the harness unchanged since the run (manifest.json digests the harness files)
- [ ] `uv run python -m kit artifacts <entry>` passes
- [ ] `uv run python -m kit check <entry>` ends with `ready to submit`
- [ ] Repository size under 1 GiB including history
- [ ] Public GitHub repository; exact 40-character SHA recorded

## Writeup (Kaggle, at most 2,000 words)

- [x] Draft structure (`docs/WRITEUP_DRAFT.md`), with measured sections left empty
- [x] Architecture figure (`docs/figures/architecture.png`)
- [ ] Score-vs-cost figure (`research/figures.py score-cost`, from ledger rows only)
- [ ] Dev failure breakdown figure (`research/figures.py failures`, from ledger rows only)
- [ ] Cover image
- [ ] GitHub URL and SHA at the top
- [ ] Model used for artifacts stated exactly
- [ ] Word count at most 2,000

## Stage 2 risks to recheck before submitting

- 2 CPU / 4 GB / 6 h per task: at most 8 requests in flight and clipped tool output; the 13 MB write plus parallel reads test passes. Peak memory under a real 6 h run is unmeasured.
- HTTP 400s and crashes count against the entry: 400 adaptation, retries and the guaranteed `done` are covered by e2e tests; recheck on the real proxy.
- Reproducibility re-run of a dev sample: keep the frozen commit and model identical to the artifact run.
