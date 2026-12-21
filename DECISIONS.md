# Decisions

Each decision states the evidence it rests on. "Unmeasured" means no official
dev-set run supports it yet; those are hypotheses to test with
`research/ablate.py` once model access is authorized.

| # | Decision | Evidence / status |
|---|---|---|
| D1 | Move the entry to the repository root (`submission.yaml`, `serve.py`, `harness.py`, `LICENSE` at `/`). | Kit rules require it. `kit check` on the original layout (`veritas/` subfolder) gives `[WARN] files: this folder is below the root of its git repository` (research/kit_check_mock_model.log vs /tmp run of the original). Measured. |
| D2 | Preserve the original in git: tag `veritas-2.0-original` (commit 1ecbef9). Ablations check it out in a worktree. | Operating principle 1. Its own 24 unit tests still pass at that tag (re-run 2026-12-20). |
| D3 | Default model `google-cloud/gemini-4-neon`. | Public leaderboard: Gemini 4 Neon (agy harness) 0.507, Opus 5.5 (claude-code) 0.483. Not measured with Veritas. Variants `model_argon`, `model_opus`, `model_flash`, `model_gptoss` are prepared. |
| D4 | Token budget 40M per task (`VERITAS_TOKEN_BUDGET`), 400 turns; the original used 5M / 240. | Unmeasured hypothesis: the 6 h limit, not tokens, should bind on hard tasks. Cost axis variants `budget_10m`, `budget_5m` exist so the score-vs-cost frontier can be measured, not assumed. |
| D5 | Phases: survey, plan/register, work, completion gate, fresh-context read-only verifier, transactional repair (snapshot and roll back if validation gets worse), final message. | Carried from the original's author/review/repair idea. Mechanics verified by e2e tests (verifier cannot modify deliverables; a repair that breaks a file is rolled back). Score effect unmeasured: variants `no_verify`, `rounds2`, `no_gate`. |
| D6 | Engineering toolkit `vt/` is stdlib-only, Python 3.8+, uploaded to `/tmp/vt` in the task container and run with `exec`. | The task container's packages are unknown; stdlib avoids installs and network. Self-test passes on Python 3.8.20 and 3.12. Value unmeasured: variant `no_toolkit`. |
| D7 | Documents (PDF, xlsx, docx, pptx, IFC, images) are parsed on the serve side by `docs_local.py` from bytes read through the protocol. Only pypdfium2 + pillow are added. | Keeps the task container untouched; image crops let the model look at drawing details. Rotation handling verified on 0/90/180/270 pages. |
| D8 | The language model client speaks the OpenAI-compatible API only, with streaming, retries with Retry-After and backoff, 400 parameter adaptation, context-overflow compaction, and Gemini thought-signature round-tripping. | Kit gives an OpenAI-compatible `/v1` proxy for every google-cloud model. Fault handling verified against the mock model over real TCP. Behavior on the real proxy is unverified (no credentials). |
| D9 | The wrap-up step only runs when the model produced no final text. | Found when the wrap-up replaced a correct short answer ("done") in the kit smoke flow. Measured (e2e and kit smoke pass). |
| D10 | Test doubles (`tests/mocks/`) are used only for tests and the local kit check; they never produce `artifacts/`. | Operating principle 8 and the kit's artifact rules. |
| D11 | Competition rule conflict: the Kaggle page allows dev artifacts from a local model if documented; the kit's `docs/rules.md` expects the declared google-cloud model. We will produce artifacts only with the declared google-cloud model, through the official `eval/run.py`, after the user authorizes the spend. | Strictest reading of both sources. |
| D12 | No hidden-task or task-ID logic anywhere. Mock policies parse instruction text generically. | Operating principle 4; reviewable by grep (no dev task ids in the code). |
| D13 | VM-only fix: added `iptables-legacy -I DOCKER-USER -i/-o br-+ -j ACCEPT` so user-defined Docker networks pass traffic on this VM. Not part of the entry. | A stale legacy FORWARD DROP policy blocked every bridge network; the kit's model stage timed out until this was fixed. Internal networks still block the internet (verified). |
