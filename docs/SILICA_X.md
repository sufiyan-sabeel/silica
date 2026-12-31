# Silica X — Advanced Systems Evolution

**Silica X** is an additive, 100% backward-compatible evolution of Silica (`0.10.1`), inspired by concepts from the Blood programming language without replacing Silica's syntax, keywords, runtime semantics, bytecode format, or least-privilege capability model.

> **Compatibility guarantee:** Every existing Silica keyword (`sprint`, `dit`, `oui`, `nein`, `und`, `ou`, `non`, `si`, `sino`, `tant`, `per`, `sfn`, `ret`, `use`, `let`, `const`, `struct`, `class`, `private`, `static`, `fin`, `halt`, `break`, `continue`), operator rule, `i64` wrapping rule, truncation-toward-zero division rule, and default-deny capability rule is preserved unchanged.

## New Silica X Modules

| Module | Purpose |
|---|---|
| `silica.types_x` | Union types (`Int \| String`), intersection types (`Numeric & Orderable`), refinement types (`Int where x > 0`), extended constraints (`Hashable`, `Displayable`, `Comparable`), exhaustiveness checking, and type suggestions. |
| `silica.ownership` | Opt-in ownership & borrow checker (`OWNED`, `MOVED`, `BORROWED_IMM`, `BORROWED_MUT`, `DROPPED`) catching use-after-move, double-move, aliasing violations, const reassignment, and double-drop with zero runtime overhead. |
| `silica.effects` | Typed effect inference over Silica ASTs mapped directly to `CapabilitySet`, plus scoped service substitutes: `MemoryFs`, `FixedClock`, `SeededRandom`, and `CaptureConsole`. |
| `silica.concurrency` | Structured concurrency primitives: `TaskScope`, `Task`, `CancellationToken`, `parallel`, `race`, `with_timeout`, `Channel`, and virtual-time `DeterministicScheduler`. |
| `silica.comptime` | Extended compile-time evaluator (`eval_const`, `collect_const_env`, `assert_const`) and inspectable derive codegen (`eq`, `debug`, `json`, `cli`, `http`). |
| `silica.testing_x` | Property-based testing with deterministic seed replay and automatic shrinking, `Fixture`, `assert_eq`, `assert_raises`, and `benchmark`. |
| `silica.cache` | Out-of-project content-addressed SHA-256 incremental compilation cache (`~/.cache/silica` or `SILICA_CACHE_DIR`). |
| `silica.cli_x` | New additive CLI commands: `silica ownership`, `silica effects`, `silica derive`, `silica cache`, and `silica x`. |

## Quick Examples

### CLI Commands

```sh
silica x                                    # Overview of Silica X features
silica ownership examples/structs_demo.sc   # Opt-in move/borrow/drop check
silica effects examples/fs_demo.sc          # Infer effects & required capabilities
silica derive examples/structs_demo.sc --kind eq,debug,json,cli,http
silica cache info                           # Inspect incremental bytecode cache
silica cache clear                          # Clear cached .sbc entries
```

### Advanced Types (`silica.types_x`)

```python
from silica.types_x import parse_type_x, check_refinement_value, check_exhaustiveness

pos = parse_type_x("Int where x > 0")
check_refinement_value(42, pos)             # ok
# check_refinement_value(0, pos)            # raises SilicaTypeError

report = check_exhaustiveness(["Red", "Green", "Blue"], ["Red", "Green"])
# report.missing == ("Blue",)
```

### Testable Effects (`silica.effects`)

```python
from silica.effects import MemoryFs, FixedClock, provide, current_services

with provide(fs=MemoryFs({"page_size.txt": "50"}), clock=FixedClock(1000)):
    assert current_services().fs.read_text("page_size.txt") == "50"
    current_services().clock.advance(25)
    assert current_services().clock.now_ms() == 1025
```

### Structured Concurrency (`silica.concurrency`)

```python
from silica.concurrency import parallel, race, DeterministicScheduler

results = parallel([lambda: 1 + 1, lambda: 2 + 2])   # [2, 4]
sched = DeterministicScheduler()
winner = sched.race([(40, lambda: "primary"), (10, lambda: "replica")])  # "replica"
```

### Property Testing with Shrinking (`silica.testing_x`)

```python
from silica.testing_x import check_property

check_property(
    "all rows fit",
    lambda rng: rng.randint(0, 1000),
    lambda rows: (rows // 25) * 25 >= rows,
    seed=0,
)
# Shrinks counterexample directly to 1 with replay seed=0
```

## Known Limitations & Honest Scope

- **No breaking syntax migration:** Silica X features are exposed as additive compiler modules and CLI subcommands rather than forcing new reserved keywords into Silica's lexer (`silica/tokens.py`), ensuring 100% compatibility with all existing `.sc` files.
- **Native/WASM backend:** Not introduced in this pass; Silica continues running on its verified `.sbc` v1.0 stack VM.
- **Ownership checking:** Opt-in static analysis (`silica ownership`) rather than enforced globally on legacy programs; intra-procedural scope tracking only.
- **Language Server Protocol (LSP):** Not bundled as a standalone daemon in this pass; Silica continues shipping its Script Mode browser IDE (`silica ide`).
