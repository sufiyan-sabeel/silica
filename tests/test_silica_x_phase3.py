"""Phase 3 tests for Silica X:
  - Contextual `where` refinement types in real Silica source & compile-time errors
  - Legacy `where` identifier preservation
  - Conservative branch ownership merging
  - Standalone JSON-RPC 2.0 LSP server (diagnostics, symbols, completion, hover)
  - Real end-to-end execution of examples/silica_x/*.sc
"""

import io
import os
import subprocess
import sys
import unittest

from silica.engine import compile_source, run_source
from silica.errors import SilicaTypeError
from silica.lexer import tokenize
from silica.lsp import SilicaLSPServer
from silica.ownership import check_ownership
from silica.parser import parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ContextualRefinementTypeTests(unittest.TestCase):
    def test_legacy_where_identifier_still_works(self):
        src = """
sfn main() {
    let where = "Chikkamagaluru"
    sprint(where)
}
"""
        buf = io.StringIO()
        self.assertEqual(run_source(src, stdout=buf), 0)
        self.assertEqual(buf.getvalue().strip(), "Chikkamagaluru")

    def test_valid_refinements_compile_and_run(self):
        src = """
sfn clamp_pos(v: Int where x >= 0) -> Int where r >= 0 {
    ret v
}

sfn main() {
    let count: Int where x > 0 = 42
    let pct: Int where n >= 0 und n <= 100 = 85
    sprint(clamp_pos(count))
    sprint(pct)
}
"""
        buf = io.StringIO()
        self.assertEqual(run_source(src, stdout=buf), 0)
        self.assertEqual(buf.getvalue().splitlines(), ["42", "85"])

    def test_invalid_refinement_literal_fails_at_compile_time(self):
        src = """
sfn main() {
    let bad: Int where x > 0 = -5
}
"""
        with self.assertRaises(SilicaTypeError) as ctx:
            compile_source(src, filename="bad_ref.sc")
        self.assertEqual(ctx.exception.filename, "bad_ref.sc")
        self.assertGreater(ctx.exception.line, 0)
        self.assertIn("violates refinement", ctx.exception.message)

    def test_invalid_compound_refinement_fails_at_compile_time(self):
        src = """
sfn main() {
    let pct: Int where n >= 0 und n <= 100 = 150
}
"""
        with self.assertRaises(SilicaTypeError):
            compile_source(src, filename="bad_pct.sc")


class OwnershipBranchTests(unittest.TestCase):
    def test_conservative_branch_move_detected(self):
        src = """
let items = [1, 2, 3]
si oui {
    let moved = items
}
sprint(items)
"""
        tokens, _ = tokenize(src, "branch.sc")
        prog = parse(tokens, "branch.sc")
        errs = check_ownership(prog, "branch.sc")
        self.assertTrue(any("moved" in e.message for e in errs))


class LSPServerTests(unittest.TestCase):
    def test_lsp_lifecycle_diagnostics_symbols_completion_hover(self):
        server = SilicaLSPServer()

        init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init[0]["result"]["serverInfo"]["name"], "silica-lsp")

        # Open a valid file
        uri = "file:///demo.sc"
        valid_src = "struct Point { x: Int }\nsfn main() { sprint(1) }\n"
        out = server.handle_message({
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": valid_src}},
        })
        self.assertEqual(out[0]["method"], "textDocument/publishDiagnostics")
        self.assertEqual(out[0]["params"]["diagnostics"], [])

        syms = server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "textDocument/documentSymbol",
            "params": {"textDocument": {"uri": uri}},
        })
        names = [s["name"] for s in syms[0]["result"]]
        self.assertIn("Point", names)
        self.assertIn("main", names)

        comps = server.handle_message({
            "jsonrpc": "2.0", "id": 3, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}},
        })
        labels = [c["label"] for c in comps[0]["result"]]
        self.assertIn("sfn", labels)
        self.assertIn("Int", labels)
        self.assertIn("Point", labels)

        hover = server.handle_message({
            "jsonrpc": "2.0", "id": 4, "method": "textDocument/hover",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 1}},
        })
        self.assertIn("sfn", hover[0]["result"]["contents"]["value"])

        # Change to invalid source -> real compiler diagnostic emitted
        bad = server.handle_message({
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri},
                "contentChanges": [{"text": "sfn main() { let x: Int where n > 0 = -1 }\n"}],
            },
        })
        diags = bad[0]["params"]["diagnostics"]
        self.assertEqual(len(diags), 1)
        self.assertIn("refinement", diags[0]["message"])

        shutdown = server.handle_message({"jsonrpc": "2.0", "id": 5, "method": "shutdown"})
        self.assertTrue(server.shutdown_requested)
        self.assertIsNone(shutdown[0]["result"])


class RealSilicaXExamplesTests(unittest.TestCase):
    def _run_cli(self, relpath):
        full = os.path.join(ROOT, relpath)
        proc = subprocess.run(
            [sys.executable, "-m", "silica", "run", full],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip().splitlines()

    def test_refinements_demo_runs_end_to_end(self):
        lines = self._run_cli("examples/silica_x/refinements_demo.sc")
        self.assertEqual(lines, ["Bengaluru", "42", "85", "ID:1001", "ID:SX-99", "98"])

    def test_data_pipeline_runs_end_to_end(self):
        lines = self._run_cli("examples/silica_x/data_pipeline.sc")
        self.assertEqual(lines[0], "orders=2")
        self.assertEqual(lines[1], "total_qty=7")
        self.assertIn('"count"', lines[2])
        self.assertIn('"total_qty"', lines[2])


if __name__ == "__main__":
    unittest.main()
