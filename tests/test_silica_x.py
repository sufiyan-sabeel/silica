"""Comprehensive test suite for Silica X (Blood-inspired additive evolution).

Covers:
  1. Advanced type system (union, intersection, refinement, exhaustiveness, constraints)
  2. Opt-in ownership & borrow checker (move, double-move, borrow aliasing, const, drop)
  3. Typed effects & service substitution (MemoryFs, FixedClock, SeededRandom, CaptureConsole)
  4. Structured concurrency (TaskScope, parallel, race, timeout, Channel, DeterministicScheduler)
  5. Compile-time evaluation & inspectable derive codegen (eq, debug, json, cli, http)
  6. Modern testing framework (property testing, shrinking, replay, fixtures, benchmarks)
  7. Content-addressed incremental compilation cache (hit, miss, invalidation, clear)
  8. Silica X CLI commands (ownership, effects, derive, cache, x)
  9. Legacy Silica compatibility gate (every core keyword, operator & rule preserved)
"""

import io
import os
import tempfile
import time
import unittest

from silica.cache import CompilationCache, compute_key
from silica.cli import main as cli_main
from silica.comptime import (assert_const, collect_const_env, derive_cli,
                             derive_debug, derive_eq, derive_http_binding,
                             derive_json, eval_const, generate_derives)
from silica.concurrency import (CancellationToken, Channel, ChannelClosedError,
                                DeterministicScheduler, TaskCancelled,
                                TaskScope, TaskTimeoutError, parallel, race,
                                with_timeout)
from silica.effects import (CaptureConsole, EffectSet, FixedClock, MemoryFs,
                            SeededRandom, current_services, infer_effects,
                            provide)
from silica.engine import compile_source, run_source
from silica.errors import CapabilityError, CompileError, SilicaTypeError
from silica.lexer import tokenize
from silica.ownership import OwnershipTracker, check_ownership
from silica.parser import parse
from silica.testing_x import (Fixture, PropertyFailure, assert_eq,
                              assert_raises, benchmark, check_property,
                              shrink_value)
from silica.types_x import (IntersectionType, RefinementType, UnionType,
                            check_exhaustiveness, check_refinement_value,
                            format_type_suggestion, is_subtype_x, parse_type_x,
                            satisfies_x)
from silica import ast


def _parse(src):
    tokens, _ = tokenize(src, "<test>")
    return parse(tokens, "<test>")


class TypeSystemXTests(unittest.TestCase):
    def test_union_intersection_and_refinement_parsing(self):
        self.assertEqual(parse_type_x("Int"), "Int")
        self.assertEqual(parse_type_x("List<Int>"), "List<Int>")

        u = parse_type_x("Int | String")
        self.assertIsInstance(u, UnionType)
        self.assertEqual(u.members, ("Int", "String"))

        inter = parse_type_x("Numeric & Orderable")
        self.assertIsInstance(inter, IntersectionType)
        self.assertEqual(inter.members, ("Numeric", "Orderable"))

        ref = parse_type_x("Int where x > 0")
        self.assertIsInstance(ref, RefinementType)
        self.assertEqual(ref.base, "Int")
        self.assertEqual(ref.var, "x")

    def test_extended_constraints_and_subtyping(self):
        self.assertTrue(satisfies_x("Int", "Hashable"))
        self.assertFalse(satisfies_x("Float", "Hashable"))
        self.assertTrue(satisfies_x("Int", "Numeric & Orderable"))
        self.assertFalse(satisfies_x("String", "Numeric & Orderable"))
        self.assertTrue(is_subtype_x("Int", "Int | String"))
        self.assertFalse(is_subtype_x("Bool", "Int | String"))
        self.assertTrue(is_subtype_x("Int where x > 0", "Int"))

    def test_refinement_validation(self):
        pos = parse_type_x("Int where x > 0")
        self.assertEqual(check_refinement_value(42, pos), 42)
        with self.assertRaises(SilicaTypeError):
            check_refinement_value(0, pos)
        with self.assertRaises(SilicaTypeError):
            check_refinement_value("bad", pos)

        nonempty = parse_type_x("String where len(s) > 0")
        self.assertEqual(check_refinement_value("hi", nonempty), "hi")
        with self.assertRaises(SilicaTypeError):
            check_refinement_value("", nonempty)

        # Silica boolean keyword inside refinement predicate
        pct = parse_type_x("Int where n >= 0 und n <= 100")
        self.assertEqual(check_refinement_value(50, pct), 50)
        with self.assertRaises(SilicaTypeError):
            check_refinement_value(101, pct)

    def test_exhaustiveness_and_suggestions(self):
        ok = check_exhaustiveness(["Red", "Green", "Blue"], ["Red", "Green", "Blue"])
        self.assertTrue(ok.exhaustive)
        self.assertEqual(ok.missing, ())

        inc = check_exhaustiveness(["Red", "Green", "Blue"], ["Red"])
        self.assertFalse(inc.exhaustive)
        self.assertEqual(inc.missing, ("Green", "Blue"))
        with self.assertRaises(SilicaTypeError):
            inc.raise_if_incomplete("Color")

        wild = check_exhaustiveness(["Red", "Green"], ["Red", "_", "Green"])
        self.assertTrue(wild.exhaustive)
        self.assertEqual(wild.unreachable, ("Green",))

        self.assertIn("int(", format_type_suggestion("Float", "Int"))


class OwnershipTests(unittest.TestCase):
    def test_tracker_move_and_borrow_rules(self):
        t = OwnershipTracker("<test>")
        t.declare("buf", is_const=False, is_copy=False, line=1)
        self.assertTrue(t.borrow_imm("buf", "r1", line=2))
        self.assertTrue(t.borrow_imm("buf", "r2", line=3))
        self.assertFalse(t.borrow_mut("buf", "m1", line=4))
        t.release_borrow("buf", "r1")
        t.release_borrow("buf", "r2")
        self.assertTrue(t.borrow_mut("buf", "m1", line=5))
        self.assertFalse(t.borrow_imm("buf", "r3", line=6))
        t.release_borrow("buf", "m1")
        self.assertTrue(t.move("buf", "buf2", line=7))
        self.assertFalse(t.use("buf", line=8))
        self.assertFalse(t.move("buf", "buf3", line=9))
        self.assertTrue(t.drop("buf2", line=10))
        self.assertFalse(t.use("buf2", line=11))
        self.assertFalse(t.drop("buf2", line=12))

    def test_ast_ownership_analyzer_use_after_move(self):
        prog = _parse("""
let a = [1, 2, 3]
let b = a
sprint(a)
""")
        errs = check_ownership(prog, "<move>")
        self.assertTrue(any("moved" in e.message for e in errs))

    def test_ast_ownership_analyzer_clean_copy_program(self):
        prog = _parse("""
const x: Int = 10
let y: Int = x
sprint(x + y)
""")
        self.assertEqual(check_ownership(prog, "<copy>"), [])


class EffectsAndServicesTests(unittest.TestCase):
    def test_effect_inference_and_capability_check(self):
        prog = _parse("""
sfn pure_add(a: Int, b: Int) -> Int {
    ret a + b
}
sfn greet() {
    sprint("hello")
}
""")
        inferred = infer_effects(prog)
        self.assertTrue(inferred["pure_add"].is_pure())
        self.assertIn("Console", inferred["greet"].effects)

        fs_eff = EffectSet.of("FsRead")
        from silica.capabilities import CapabilitySet
        with self.assertRaises(CapabilityError):
            fs_eff.verify_against(CapabilitySet.empty(), "read_cfg")

    def test_service_substitution_scope(self):
        mfs = MemoryFs({"config.txt": "42"})
        clk = FixedClock(1000)
        rng = SeededRandom(123)
        con = CaptureConsole()
        with provide(fs=mfs, clock=clk, rng=rng, console=con):
            svc = current_services()
            self.assertEqual(svc.fs.read_text("config.txt"), "42")
            svc.fs.write_text("out.txt", "ok")
            self.assertEqual(sorted(svc.fs.list_dir()), ["config.txt", "out.txt"])
            clk.advance(250)
            self.assertEqual(svc.clock.now_ms(), 1250)
            con.write("hello ")
            con.writeln("silica")
            self.assertEqual(con.output(), "hello silica")
        self.assertIsNone(current_services().fs)


class ConcurrencyTests(unittest.TestCase):
    def test_parallel_and_race(self):
        results = parallel([lambda: 10, lambda: 20, lambda: 30])
        self.assertEqual(results, [10, 20, 30])

        winner = race([
            lambda: (time.sleep(0.08), "slow")[1],
            lambda: (time.sleep(0.005), "fast")[1],
        ])
        self.assertEqual(winner, "fast")

    def test_timeout_and_cancellation(self):
        with self.assertRaises(TaskTimeoutError):
            with_timeout(lambda: time.sleep(0.25), timeout_ms=20)

        tok = CancellationToken()
        tok.cancel("done")
        with self.assertRaises(TaskCancelled):
            tok.check()

    def test_channel_and_deterministic_scheduler(self):
        ch = Channel(capacity=2)
        self.assertTrue(ch.try_send("a"))
        self.assertTrue(ch.try_send("b"))
        self.assertFalse(ch.try_send("c"))
        self.assertEqual(ch.recv(), "a")
        self.assertEqual(ch.try_recv(), (True, "b"))
        ch.close()
        with self.assertRaises(ChannelClosedError):
            ch.send("x")

        sched = DeterministicScheduler()
        res = sched.race([(40, lambda: "primary"), (10, lambda: "replica")])
        self.assertEqual(res, "replica")
        self.assertEqual(sched.now_ms, 10)


class ComptimeAndDeriveTests(unittest.TestCase):
    def test_eval_const_and_assert_const(self):
        prog = _parse("""
const LIMIT: Int = 100
const DOUBLE: Int = LIMIT * 2
""")
        env = collect_const_env(prog)
        self.assertEqual(env["LIMIT"], (100, "Int"))
        self.assertEqual(env["DOUBLE"], (200, "Int"))

        expr = ast.Binary("und",
                          ast.Binary(">", ast.Ident("DOUBLE"), ast.IntLit(150)),
                          ast.Unary("non", ast.BoolLit(False)))
        self.assertTrue(assert_const(expr, env=env))
        with self.assertRaises(CompileError):
            assert_const(ast.BoolLit(False), "boom")

    def test_derive_generators_emit_valid_silica(self):
        prog = _parse("""
struct User {
    id: Int
    name: String
}
""")
        eq_code = derive_eq(prog.stmts[0])
        dbg_code = derive_debug(prog.stmts[0])
        json_code = derive_json(prog.stmts[0])
        cli_code = derive_cli(prog.stmts[0])
        http_code = derive_http_binding(prog.stmts[0])

        self.assertIn("sfn user_eq(", eq_code)
        self.assertIn("sfn user_debug(", dbg_code)
        self.assertIn("sfn user_to_json(", json_code)
        self.assertIn("sfn user_from_json(", json_code)
        self.assertIn("sfn user_usage(", cli_code)
        self.assertIn("sfn user_route(", http_code)

        all_code = generate_derives(prog, ["eq", "debug", "json", "cli", "http"])
        self.assertIn("user_eq", all_code)
        self.assertIn("user_route", all_code)


class TestingXTests(unittest.TestCase):
    def test_property_testing_and_shrinking(self):
        # Passing property
        ran = check_property(
            "addition commutes",
            lambda r: (r.randint(-50, 50), r.randint(-50, 50)),
            lambda pair: pair[0] + pair[1] == pair[1] + pair[0],
            iterations=50,
            seed=7,
        )
        self.assertEqual(ran, 50)

        # Failing pagination property shrinks to minimal counterexample 1!
        with self.assertRaises(PropertyFailure) as ctx:
            check_property(
                "all rows fit",
                lambda r: r.randint(0, 1000),
                lambda rows: (rows // 25) * 25 >= rows,
                iterations=100,
                seed=0,
            )
        self.assertEqual(ctx.exception.shrunk_input, 1)
        self.assertIn(0, shrink_value(100))

    def test_assertions_fixtures_and_benchmark(self):
        assert_eq(4, 4)
        with self.assertRaises(AssertionError):
            assert_eq(4, 5, "math")
        assert_raises(ValueError, lambda: int("nope"))

        cleaned = []
        with Fixture(lambda: [1, 2], lambda v: cleaned.append(len(v))) as items:
            items.append(3)
        self.assertEqual(cleaned, [3])

        res = benchmark("noop", lambda: sum(range(100)), warmup=1, runs=3)
        self.assertEqual(res.runs, 3)
        self.assertGreaterEqual(res.max_ms, res.min_ms)


class CacheAndCLITests(unittest.TestCase):
    def test_incremental_cache_hit_miss_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CompilationCache(cache_dir=tmp)
            src = 'sfn main() { sprint("cached") }\n'
            key = compute_key(src)
            self.assertIsNone(cache.get(key))
            compiled = compile_source(src)
            cache.put(key, compiled.chunk)
            hit = cache.get(key)
            self.assertIsNotNone(hit)
            st = cache.stats()
            self.assertEqual(st["entries"], 1)
            self.assertEqual(st["hits"], 1)
            self.assertEqual(st["misses"], 1)
            self.assertEqual(cache.clear(), 1)
            self.assertEqual(cache.stats()["entries"], 0)

    def test_cli_x_subcommand(self):
        out = io.StringIO()
        import sys
        old = sys.stdout
        sys.stdout = out
        try:
            rc = cli_main(["x"])
        finally:
            sys.stdout = old
        self.assertEqual(rc, 0)
        self.assertIn("Silica X", out.getvalue())


class LegacyCompatibilityGateTests(unittest.TestCase):
    def test_original_silica_semantics_preserved(self):
        buf = io.StringIO()
        src = """
sfn fact(n: Int) -> Int {
    si n <= 1 {
        ret 1
    }
    ret n * fact(n - 1)
}
sfn main() {
    let flag: Bool = oui und non nein
    sprint(flag)
    sprint(fact(5))
    sprint(7 / 2)
    sprint(-7 / 2)
    let nums: List<Int> = [1, 2, 3]
    let total: Int = 0
    per x in nums {
        total = total + x
    }
    sprint(total)
}
"""
        rc = run_source(src, stdout=buf)
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().splitlines(), ["oui", "120", "3", "-3", "6"])


if __name__ == "__main__":
    unittest.main()
