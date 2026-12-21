import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "research"))

import ablate  # noqa: E402
import ledger  # noqa: E402

BASE = """name: veritas
model_api: google-cloud/gemini-4-neon
install: >-
  uv venv --python 3.12 /opt/harness/venv
  && uv pip install -r {src}/requirements.txt
serve: python {src}/serve.py
env:
  A: "1"
  B: '2'
"""


class RenderSubmission(unittest.TestCase):
    def test_model_and_env_merge(self):
        out = ablate.render_submission(BASE, "google-cloud/gemini-4-argon", {"B": "3", "C": "x"})
        self.assertIn("model_api: google-cloud/gemini-4-argon\n", out)
        self.assertIn("  && uv pip install -r {src}/requirements.txt\n", out)
        self.assertIn('  A: "1"', out)
        self.assertIn('  B: "3"', out)
        self.assertIn('  C: "x"', out)
        self.assertEqual(out.count("env:"), 1)

    def test_no_env_block_added_when_empty(self):
        base = BASE.split("env:")[0]
        self.assertNotIn("env:", ablate.render_submission(base, None, None))


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = ledger.LEDGER
        ledger.LEDGER = pathlib.Path(self.tmp.name) / "ledger.jsonl"

    def tearDown(self):
        ledger.LEDGER = self.old
        self.tmp.cleanup()

    def results(self, scores, kinds=None):
        kinds = kinds or ["ok"] * len(scores)
        p = pathlib.Path(self.tmp.name) / ("r%d.json" % len(os.listdir(self.tmp.name)))
        p.write_text(json.dumps({
            "submission": "x", "model": "m", "score": sum(scores) / len(scores), "complete": True,
            "tasks": [{"id": "t%d" % i, "score": s, "measured": k in ("ok", "harness"), "kind": k, "status": k,
                       "seconds": 10.0, "tokens": {"input": 100, "cache": 5, "output": 7}} for i, (s, k) in enumerate(zip(scores, kinds))],
        }))
        return p

    def test_from_results_totals_and_failures(self):
        r = ledger.from_results(self.results([0.5, 1.0, 0.0], ["ok", "harness", "evaluator"]))
        self.assertEqual(r["tokens"], {"input": 300, "cached": 15, "output": 21})
        self.assertEqual([f["id"] for f in r["failures"]], ["t1", "t2"])
        self.assertIsNone(r["cost_usd"])

    def test_paired_sign_test(self):
        ledger.append(ledger.from_results(self.results([0.0] * 8)))
        ledger.append(ledger.from_results(self.results([1.0] * 8)))
        out = ledger.paired(1, 2)
        self.assertEqual((out["wins"], out["losses"], out["pairs"]), (8, 0, 8))
        self.assertAlmostEqual(out["sign_test_p"], 2 / 256)
        self.assertAlmostEqual(out["mean_diff"], 1.0)


if __name__ == "__main__":
    unittest.main()
