"""Exercise the completion gate and rollback with real local toolkit commands."""
import asyncio
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import harness
from bridge import Bridge


class Guardrails(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.start_patch(patch.object(harness, "REMOTE_VT", str(ROOT / "vt")))
        bridge = Bridge(None, {"workdir": tmp.name})
        bridge.exec = self.execute
        self.agent = harness.Agent(bridge, None)
        self.agent.toolkit_ready = True
        self.path = self.root / "load.json"
        self.path.write_text('{"load":42}')
        self.agent.register({"deliverables": ["load.json"], "requirements": []})

    def start_patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    async def execute(self, command, *args, **kwargs):
        import os
        proc = await asyncio.create_subprocess_shell(
            command, cwd=self.root, stdout=asyncio.subprocess.PIPE,
            env=dict(os.environ, VT_SNAP_ROOT=str(self.root / "snap")))
        output, _ = await proc.communicate()
        return {"exit_code": proc.returncode, "output": output.decode()}

    async def test_exec_invalidates_previous_validation(self):
        self.assertFalse(await self.agent.gate())
        await self.agent.run_tool("exec", {"command": "echo broken > load.json"})
        self.assertTrue(await self.agent.gate())

    async def test_reregister_cannot_bypass_missing_file(self):
        self.path.unlink()
        self.agent.register({"deliverables": [], "requirements": [], "answer_only": True})
        self.assertTrue(await self.agent.gate())

    async def test_absolute_directory_is_checked(self):
        path = self.root / "empty"
        path.mkdir()
        self.agent.register({"deliverables": [str(path) + "/"], "requirements": []})
        self.assertTrue(await self.agent.gate())

    async def test_unadvertised_verifier_calls_are_rejected(self):
        self.agent.phase = "verify"
        with self.assertRaises(PermissionError):
            await self.agent.run_tool("register", {"deliverables": [], "requirements": []})

    async def test_failed_snapshot_prevents_repair(self):
        self.agent.snapshot = AsyncMock(return_value=None)
        self.agent.loop = AsyncMock(return_value=("done", [], True))
        self.assertFalse(await self.agent.repair([], [], {}))
        self.agent.loop.assert_not_called()

    async def test_interrupted_verification_restores_files(self):
        async def fail(*args, **kwargs):
            self.path.unlink()
            raise RuntimeError("model offline")
        self.agent.loop = fail
        with self.assertRaisesRegex(RuntimeError, "offline"):
            await self.agent.verify(.9)
        self.assertEqual(self.path.read_text(), '{"load":42}')

    async def test_unfinished_repair_restores_content_and_message(self):
        async def partial(*args, **kwargs):
            self.path.write_text("{}")
            self.agent.final_text = "provisional"
            return "", [], False
        self.agent.loop = partial
        self.agent.final_text = "original"
        self.assertFalse(await self.agent.repair([], [], {}))
        self.assertEqual(self.path.read_text(), '{"load":42}')
        self.assertEqual(self.agent.final_text, "original")

    async def test_failed_restore_warns_instead_of_claiming_success(self):
        self.agent.final_text = "done"
        self.agent.b.exec = AsyncMock(return_value={"exit_code": 1})
        with self.assertRaises(RuntimeError):
            await self.agent.restore("pre_verify", {str(self.path): "expected"})
        self.assertIn("could not be confirmed", self.agent.final_message())

    async def test_verifier_without_snapshot_has_no_shell_or_mcp(self):
        self.agent.sessions["mock"] = object()
        self.agent.phase = "verify"
        tools = {t["function"]["name"] for t in self.agent.tools_for("verify")}
        self.assertFalse({"exec", "mcp_call"} & tools)
        with self.assertRaises(PermissionError):
            await self.agent.run_tool("exec", {"command": "true"})

    def test_verdict_shape_and_negation(self):
        self.assertEqual(harness.parse_verdict("No defects found.")["verdict"], "pass")
        report = harness.parse_verdict('{"verdict":"defects","defects":["wrong units"]}')
        self.assertEqual(report["defects"][0]["severity"], "major")

    async def test_gate_repeats_spreadsheet_checks(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active["A1"] = 42
        path = str(self.root / "report.xlsx")
        book.save(path)
        self.agent.register({"deliverables": [path], "requirements": []})
        result = await self.agent.validate(path, [{"sheet": "Sheet", "cell": "A1", "expected": 42}])
        self.assertTrue(result["ok"], result)
        book.active["A1"] = 24
        book.save(path)
        self.assertTrue(await self.agent.gate())
