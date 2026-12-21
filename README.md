# Veritas

An agent harness for Google's Physical-Engineering's Last Exam (PLE). It
drives a google-cloud model through engineering tasks over the PLE protocol
v1 WebSocket. It surveys the inputs, registers the task's deliverables and
requirements, works with an engineering toolkit, and refuses to finish until
the deliverables exist and validate. A fresh-context, read-only verifier then
audits the result, and repairs are rolled back if they make things worse.

Status: no dev-set score has been measured yet (see `STATUS.md`).

![architecture](docs/figures/architecture.png)

## Layout

| Path | What |
|---|---|
| `submission.yaml`, `serve.py`, `harness.py` | Entry point and agent loop (phases, budgets, completion gate, verifier, repair) |
| `bridge.py` | Protocol v1: request ids, in-flight limit, timeouts, cancel, chunked files |
| `llm.py` | OpenAI-compatible streaming client: retries, 400 adaptation, compaction, Gemini signatures |
| `mcp_client.py` | MCP Streamable HTTP client (sessions, paging, expiry) |
| `docs_local.py` | PDF/xlsx/docx/pptx/IFC/image reading and PDF crops on the serve side |
| `vt/` | Stdlib-only engineering toolkit uploaded to the task container (`python3 /tmp/vt/vt.py help`) |
| `tests/` | Mock model / evaluator / MCP server, e2e tests over TCP, randomized toolkit tests |
| `research/` | Ablation runner, experiment ledger, figures |

## Run locally

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt
MODEL_NAME=<model> MODEL_BASE_URL=<openai-compatible /v1 url> MODEL_API_KEY=<key> PORT=8765 .venv/bin/python serve.py
```

Tests (no network or credentials; dev deps: `openpyxl`, `pypdfium2`, `pillow`, `reportlab`, `httpx`, `websockets`, `matplotlib` for figures):

```bash
python tests/run_regression.py            # everything, about 1 minute
python tests/run_regression.py --quick    # skips the e2e protocol tests
python vt/vt.py selftest
```

Official checks, from a checkout of the PLE kit:

```bash
uv run python -m kit check /path/to/this/repo --cancel-test
uv run python eval/run.py /path/to/this/repo --env-file local.env   # needs model + judge + HF access
```

Configuration knobs for experiments are environment variables (`VERITAS_*`,
see `harness.py` `Config` and `llm.py`), set through `submission.yaml` `env:`.
The defaults are the production configuration.

## Docs

`STATUS.md`, `DECISIONS.md`, `EXPERIMENTS.md`, `FAILURES.md`,
`SUBMISSION_CHECKLIST.md`, `docs/WRITEUP_DRAFT.md`.

License: Apache-2.0.
