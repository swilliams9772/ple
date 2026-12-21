# Veritas 2 • PLE engineering harness

Development candidate. No official scores, model calls, or submission artifacts are included. Do not submit the zip. Unpack into a separate repo, validate with the PLE kit and generate real artifacts on the final harness. Keep the gated data outside the repository.

## Offline checks

Use Python 3.12 or 3.13 with pip. Run from the extracted folder.

```sh
python3 -m venv ../veritas-env
. ../veritas-env/bin/activate
python -m pip install -r requirements.txt
python offline_tests.py
python -m unittest discover -v
```

The first test entry point passes real masked and unmasked WebSocket frames through memory. The second uses a loopback listener. Both use fake responses. Neither calls a paid service. See TEST_RESULTS.txt for actual local results. Only the official kit can verify evaluator compatibility.

## Official validation

Clone https://github.com/google-research/ple in a sibling directory named ple. Name this extracted directory veritas. Use local Docker and uv. Review the kit's current requirements first.

```sh
cd ../ple
uv run python -m kit check ../veritas --cancel-test
uv run python -m kit artifacts ../veritas
```

A preflight without generated artifacts cannot establish submission readiness. See https://github.com/google-research/ple/blob/main/eval/README.md for authorized development runs. Never commit secrets, gated source data, traces or local model overrides. Always use eval/run.py to export artifacts. Recheck after committing the harness and artifacts. The manifest targets google-cloud/gemini-4-neon. Live runs can cost money. No runner here automatically starts one. Use only authorized, funded access under the zero-spend constraint.

## Changes and tradeoffs

- Register lists required paths, any MCP work, evidence and assumptions. Plain text alone triggers bounded retries. Only explicitly registered answer-only tasks can finish without workspace verification. The model still decides which requirements apply. A wrong contract can miss a requested output.
- Author gets 70% of usable time and cumulative reported tokens, read-only review to 90%, staged repair to 100%. Incomplete authoring at the cap can use the remaining allocation for recovery. Timeout cancellation still sends the best available summary. Default 5M is a provisional experiment, not a cost limit. Counts include cached input and can overshoot by a call. Set VERITAS_EFFORT only when supported. Unknown provider metadata requires live testing.
- Reviewer can inspect text/images, check files and calculate. It cannot execute arbitrary shell commands, write outputs or call MCP. Repair can stage text in /tmp, then verify and atomically replace one registered file at a time after digest checks. Original stays intact on precommit failure. No project-wide rollback, binary repair, or rollback of application actions. A structurally valid edit can still be wrong. Author shell access remains necessary.
- The validator runs with python3 in the task environment. Missing Python blocks automatic file completion. PDF checks only inspect markers. Office checks cover CRC, core XML, formula caches and errors. Required cell comparisons additionally need task-side openpyxl. Missing caches trigger a warning and retry, not forced conversion. Recalculate copies with installed tools. IFC parsing and GUID checks depend on task-side IfcOpenShell. Full geometry, visual checks and engineering compliance remain separate.
- Session-aware MCP client negotiates protocol, parses JSON and SSE, and pages large catalogs. Confirmation requires two successful calls and evidence. This cannot guarantee the second call actually verified state. Up to four adjacent reads run concurrently. Context trimming keeps tool groups and structured handoff. Never trust file instructions over the task.
- calculate checks signed balances and minimum-cost independent group choices. For shared capacity or interacting constraints use a separate coupled optimization and verify feasibility independently. The tests use 300 deterministic enumeration comparisons and 100 balance cases.
- WebSocket dependency pinned to the locally available 15.0.1. Test the production 3.12 image before relying on it.

## Analysis

Supply CSV columns variant,model,task,discipline,run,score,cost_usd. Match task and run IDs across variants. Run python analysis.py measurements.csv --tables-only. Install matplotlib separately to generate SVGs by omitting --tables-only. Store reports outside the harness via --out ../reports. Reference is the alphabetically first variant. Bootstrap intervals resample paired task means with replacement. They do not predict hidden ranks. Weighted proxy uses the four discipline shares, and is blank if any discipline is absent. EXPERIMENTS.md preserves the earlier experimental grid, including its smaller caps, as historical hypotheses. Add a fresh 5M arm and compare at equal settings before choosing a cap.

