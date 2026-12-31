"""End-to-end compiler integration tests for Silica X.

Proves that Silica X features work inside the real Silica pipeline:
  lexer -> parser -> checker -> ownership -> effects -> compiler -> cache -> VM.
"""

import io
import os
import tempfile
import threading
import time
import unittest

from silica.cache import CompilationCache, compute_key
from silica.capabilities import CapabilitySet
from silica.comptime import generate_derives, validate_derived_code
from silica.concurrency import (Channel, TaskScope, TaskTimeoutError,
                                parallel, race)
from silica.effects import infer_effects_transitive
from silica.engine import compile_source, run_chunk, run_source
from silica.errors import CapabilityError, SilicaTypeError
from silica.lexer import tokenize
from silica.ownership import OwnershipError
from silica.parser import parse


class RealUnionTypePipelineTests(unittest.TestCase):
    def test_valid_union_type_compiles_and_runs(self):
        src = """
sfn describe(v: Int | String) -> String {
    ret str(v)
}

sfn main() {
    let x: Int | String = 42
    sprint(describe(x))
    x = "silica-x"
    sprint(describe(x))
}
"""
        buf = io.StringIO()
        rc = run_source(src, stdout=buf)
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().splitlines(), ["42", "silica-x"])

    def test_invalid_union_assignment_rejected_by_compiler(self):
        src = """
sfn main() {
    let bad: Int | String = oui
}
"""
        with self.assertRaises(SilicaTypeError) as ctx:
            compile_source(src, filename="bad_union.sc")
        self.assertEqual(ctx.exception.filename, "bad_union.sc")
        self.assertGreater(ctx.exception.line, 0)

    def test_intersection_type_parses_and_checks(self):
        src = """
sfn main() {
    let n: Numeric & Orderable = 7
    sprint(n)
}
"""
        buf = io.StringIO()
        rc = run_source(src, stdout=buf)
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "7")

    def test_invalid_intersection_assignment_rejected(self):
        src = """
sfn main() {
    let n: Numeric & Orderable = "not-a-number"
}
"""
        with self.assertRaises(SilicaTypeError):
            compile_source(src, filename="bad_inter.sc")


class EngineIntegrationHooksTests(unittest.TestCase):
    def test_enforce_ownership_rejects_use_after_move(self):
        src = """
sfn main() {
    let a = [1, 2, 3]
    let b = a
    sprint(a)
}
"""
        # Default legacy behavior stays untouched:
        compiled = compile_source(src)
        self.assertIsNotNone(compiled.chunk)
        # Opt-in enforcement catches the move violation at compile time:
        with self.assertRaises(OwnershipError):
            compile_source(src, filename="move.sc", enforce_ownership=True)

    def test_transitive_effect_propagation_and_enforcement(self):
        src = """
use fs

sfn read_cfg() -> String {
    ret fs.read_text("cfg.txt")
}

sfn main() {
    sprint(read_cfg())
}
"""
        tokens, _ = tokenize(src, "eff.sc")
        prog = parse(tokens, "eff.sc")
        inferred = infer_effects_transitive(prog)
        self.assertIn("FsRead", inferred["read_cfg"].effects)
        self.assertIn("FsRead", inferred["main"].effects)
        self.assertIn("fs.read", inferred["main"].required_capabilities())

        with self.assertRaises(CapabilityError):
            compile_source(src, filename="eff.sc", enforce_effects=CapabilitySet.empty())

    def test_compile_source_cache_roundtrip_and_dep_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("SILICA_CACHE_DIR")
            os.environ["SILICA_CACHE_DIR"] = tmp
            try:
                src = 'sfn main() { sprint("cache-ok") }\n'
                r1 = compile_source(src, filename="c.sc", use_cache=True)
                r2 = compile_source(src, filename="c.sc", use_cache=True)
                buf = io.StringIO()
                self.assertEqual(run_chunk(r2.chunk, stdout=buf), 0)
                self.assertEqual(buf.getvalue().strip(), "cache-ok")
                self.assertEqual(len(r1.chunk.code) if hasattr(r1.chunk, "code") else len(r1.chunk.functions),
                                 len(r2.chunk.functions))

                k1 = compute_key(src, deps={"a.sc": "hash1"})
                k2 = compute_key(src, deps={"a.sc": "hash2"})
                self.assertNotEqual(k1, k2)
            finally:
                if old is None:
                    os.environ.pop("SILICA_CACHE_DIR", None)
                else:
                    os.environ["SILICA_CACHE_DIR"] = old


class DeriveAndConcurrencyHardeningTests(unittest.TestCase):
    def test_all_generated_derives_parse_through_real_silica_parser(self):
        src = """
struct Item {
    id: Int
    title: String
}
"""
        tokens, _ = tokenize(src, "item.sc")
        prog = parse(tokens, "item.sc")
        for kind in ("eq", "debug", "json", "cli", "http"):
            code = generate_derives(prog, [kind])
            parsed = validate_derived_code(code, filename="item_%s.sc" % kind, context_source=src)
            self.assertGreater(len(parsed.stmts), 0)

    def test_concurrent_cache_writes_are_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CompilationCache(cache_dir=tmp)
            src = 'sfn main() { sprint("atomic") }\n'
            chunk = compile_source(src).chunk
            key = compute_key(src)
            errors = []

            def writer():
                try:
                    for _ in range(10):
                        cache.put(key, chunk)
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=writer) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertIsNotNone(cache.get(key))

    def test_concurrency_exception_and_deadlock_safety(self):
        def boom():
            raise RuntimeError("worker failed")

        with self.assertRaises(RuntimeError):
            parallel([lambda: 1, boom, lambda: 3])

        ch = Channel(capacity=1)
        ch.send("full")
        with self.assertRaises(TaskTimeoutError):
            ch.send("overflow", timeout=0.02)

        with TaskScope() as scope:
            t = scope.spawn(lambda: (time.sleep(0.01), 99)[1])
        self.assertEqual(t.result(), 99)


if __name__ == "__main__":
    unittest.main()
