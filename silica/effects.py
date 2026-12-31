"""Silica X typed effects and testable service substitution.

Builds directly on Silica's existing least-privilege `CapabilitySet` in
`silica.capabilities`. Inspired by Blood's `needs { ... }` / `provide { ... }`
effect handlers, using Silica's own terminology:

  - Effect names: FsRead, FsWrite, FsList, Clock, Random, Net, Process, Console
  - Service providers: MemoryFs, FixedClock, SeededRandom, CaptureConsole
  - Scoped substitution: `with provide(fs=MemoryFs(), clock=FixedClock(0)):`
  - Effect inference: inspects a Silica AST to report which effects a program uses
"""

import random as _py_random
import time as _py_time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from . import ast
from .capabilities import (FS_LIST, FS_READ, FS_WRITE, GUI_RUN,
                           INTEROP_PYTHON, SPEECH_LISTEN, SPEECH_MODELS,
                           SPEECH_SPEAK, TUI_RUN, CapabilitySet)
from .errors import CapabilityError

# Canonical Silica X effect names -> backing Silica capability (when applicable).
EFFECT_CAPABILITY_MAP: Dict[str, Optional[str]] = {
    "FsRead": FS_READ,
    "FsWrite": FS_WRITE,
    "FsList": FS_LIST,
    "Clock": None,
    "Random": None,
    "Net": None,
    "Process": INTEROP_PYTHON,
    "Console": None,
    "Tui": TUI_RUN,
    "Gui": GUI_RUN,
    "SpeechSpeak": SPEECH_SPEAK,
    "SpeechListen": SPEECH_LISTEN,
    "SpeechModels": SPEECH_MODELS,
}

# Mapping of module.function calls to inferred Silica X effects.
MODULE_EFFECTS: Dict[str, str] = {
    "fs.read_text": "FsRead",
    "fs.read_lines": "FsRead",
    "fs.read_bytes": "FsRead",
    "fs.exists": "FsRead",
    "fs.write_text": "FsWrite",
    "fs.append_text": "FsWrite",
    "fs.remove": "FsWrite",
    "fs.list_dir": "FsList",
    "time.now": "Clock",
    "time.now_ms": "Clock",
    "time.sleep": "Clock",
    "random.int": "Random",
    "random.float": "Random",
    "random.choice": "Random",
    "python.call": "Process",
    "python.eval": "Process",
}


@dataclass(frozen=True)
class EffectSet:
    """An immutable set of required Silica X effects."""
    effects: FrozenSet[str] = field(default_factory=frozenset)

    @classmethod
    def pure(cls) -> "EffectSet":
        return cls(frozenset())

    @classmethod
    def of(cls, *names: str) -> "EffectSet":
        for name in names:
            if name not in EFFECT_CAPABILITY_MAP:
                raise CapabilityError(
                    "unknown Silica X effect '%s'" % name,
                    hint="known effects: %s" % ", ".join(sorted(EFFECT_CAPABILITY_MAP)),
                )
        return cls(frozenset(names))

    def union(self, other: "EffectSet") -> "EffectSet":
        return EffectSet(self.effects | other.effects)

    def is_pure(self) -> bool:
        return not self.effects

    def required_capabilities(self) -> List[str]:
        caps = []
        for eff in sorted(self.effects):
            cap = EFFECT_CAPABILITY_MAP.get(eff)
            if cap is not None and cap not in caps:
                caps.append(cap)
        return caps

    def verify_against(self, cap_set: CapabilitySet, context: str = "<program>"):
        """Check that `cap_set` grants every capability implied by these effects."""
        missing = []
        for cap in self.required_capabilities():
            if not cap_set.is_granted(cap):
                missing.append(cap)
        if missing:
            raise CapabilityError(
                "%s requires capability %s" % (context, ", ".join(missing)),
                hint="grant the missing capability or substitute a test service",
            )


def infer_effects(program) -> Dict[str, EffectSet]:
    """Infer Silica X effects per function (and `<top-level>`) from a Silica AST."""
    result: Dict[str, EffectSet] = {}

    def walk(node, found: Set[str]):
        if isinstance(node, ast.Call):
            if isinstance(node.callee, ast.Member) and isinstance(node.callee.obj, ast.Ident):
                qualified = "%s.%s" % (node.callee.obj.name, node.callee.name)
                eff = MODULE_EFFECTS.get(qualified)
                if eff is not None:
                    found.add(eff)
            elif isinstance(node.callee, ast.Ident):
                if node.callee.name in ("sprint", "dit", "input"):
                    found.add("Console")
            for arg in node.args:
                walk(arg, found)
            for _, arg, _, _ in node.named:
                walk(arg, found)
            return
        for attr in ("body", "then_block", "else_block", "expr", "value",
                     "init", "cond", "left", "right", "operand", "iterable"):
            child = getattr(node, attr, None)
            if isinstance(child, ast.Node):
                walk(child, found)
        for attr in ("stmts", "args", "items"):
            children = getattr(node, attr, None)
            if isinstance(children, list):
                for child in children:
                    if isinstance(child, ast.Node):
                        walk(child, found)

    top_found: Set[str] = set()
    for stmt in getattr(program, "stmts", ()):
        if isinstance(stmt, ast.FuncDecl):
            fn_found: Set[str] = set()
            walk(stmt.body, fn_found)
            result[stmt.name] = EffectSet(frozenset(fn_found))
        else:
            walk(stmt, top_found)
    if top_found or not result:
        result["<top-level>"] = EffectSet(frozenset(top_found))
    return result


# --- Testable Service Implementations ----------------------------------------

class MemoryFs:
    """In-memory filesystem substitute for deterministic, side-effect-free tests."""

    def __init__(self, initial: Optional[Dict[str, str]] = None):
        self.files: Dict[str, str] = dict(initial or {})

    def _norm(self, path: str) -> str:
        return path.replace("\\", "/").lstrip("./")

    def read_text(self, path: str) -> str:
        key = self._norm(path)
        if key not in self.files:
            raise FileNotFoundError("no such file in MemoryFs: %s" % path)
        return self.files[key]

    def write_text(self, path: str, content: str):
        self.files[self._norm(path)] = str(content)

    def append_text(self, path: str, content: str):
        key = self._norm(path)
        self.files[key] = self.files.get(key, "") + str(content)

    def exists(self, path: str) -> bool:
        return self._norm(path) in self.files

    def remove(self, path: str):
        key = self._norm(path)
        if key not in self.files:
            raise FileNotFoundError("no such file in MemoryFs: %s" % path)
        del self.files[key]

    def list_dir(self, prefix: str = "") -> List[str]:
        norm = self._norm(prefix).rstrip("/")
        if not norm:
            return sorted(self.files.keys())
        p = norm + "/"
        return sorted(k for k in self.files if k.startswith(p))


class FixedClock:
    """Deterministic clock substitute with controllable virtual time."""

    def __init__(self, start_ms: int = 0):
        self._now_ms = int(start_ms)

    def now_ms(self) -> int:
        return self._now_ms

    def now_s(self) -> float:
        return self._now_ms / 1000.0

    def advance(self, ms: int):
        self._now_ms += int(ms)

    def set(self, ms: int):
        self._now_ms = int(ms)


class LiveClock:
    def now_ms(self) -> int:
        return int(_py_time.time() * 1000)

    def now_s(self) -> float:
        return _py_time.time()


class SeededRandom:
    """Deterministic PRNG substitute with reproducible seed."""

    def __init__(self, seed: int = 0):
        self.seed = seed
        self._rng = _py_random.Random(seed)

    def next_int(self, low: int, high: int) -> int:
        return self._rng.randint(low, high)

    def next_float(self) -> float:
        return self._rng.random()

    def choice(self, seq):
        return self._rng.choice(seq)


class CaptureConsole:
    """In-memory console substitute capturing stdout output."""

    def __init__(self):
        self.lines: List[str] = []
        self._buf: List[str] = []

    def write(self, text: str):
        self._buf.append(str(text))

    def writeln(self, text: str = ""):
        self.lines.append("".join(self._buf) + str(text))
        self._buf.clear()

    def output(self) -> str:
        tail = "".join(self._buf)
        if tail:
            return "\n".join(self.lines + [tail])
        return "\n".join(self.lines)


class ServiceContainer:
    """Active service bindings for Silica X `provide(...)` scopes."""

    def __init__(self, fs=None, clock=None, rng=None, console=None):
        self.fs = fs
        self.clock = clock or LiveClock()
        self.rng = rng or SeededRandom(0)
        self.console = console


_SERVICE_STACK: List[ServiceContainer] = [ServiceContainer()]


def current_services() -> ServiceContainer:
    return _SERVICE_STACK[-1]


@contextmanager
def provide(fs=None, clock=None, rng=None, console=None):
    """Temporarily substitute one or more services inside a lexical scope."""
    parent = _SERVICE_STACK[-1]
    child = ServiceContainer(
        fs=fs if fs is not None else parent.fs,
        clock=clock if clock is not None else parent.clock,
        rng=rng if rng is not None else parent.rng,
        console=console if console is not None else parent.console,
    )
    _SERVICE_STACK.append(child)
    try:
        yield child
    finally:
        _SERVICE_STACK.pop()




def _extract_direct_calls(node, out):
    if isinstance(node, ast.Call):
        if isinstance(node.callee, ast.Ident):
            out.add(node.callee.name)
        for arg in node.args:
            _extract_direct_calls(arg, out)
        for _, arg, _, _ in node.named:
            _extract_direct_calls(arg, out)
        return
    for attr in ("body", "then_block", "else_block", "expr", "value",
                 "init", "cond", "left", "right", "operand", "iterable"):
        child = getattr(node, attr, None)
        if isinstance(child, ast.Node):
            _extract_direct_calls(child, out)
    for attr in ("stmts", "args", "items"):
        children = getattr(node, attr, None)
        if isinstance(children, list):
            for child in children:
                if isinstance(child, ast.Node):
                    _extract_direct_calls(child, out)


def infer_effects_transitive(program) -> Dict[str, EffectSet]:
    """Compute transitive Silica X effects across the program's call graph.

    If `main()` calls `load()` which calls `fs.read_text()`, then `main`
    inherits `FsRead` and its required capability `fs.read`.
    """
    direct = infer_effects(program)
    call_graph: Dict[str, Set[str]] = {}
    top_calls: Set[str] = set()
    for stmt in getattr(program, "stmts", ()):
        if isinstance(stmt, ast.FuncDecl):
            callees: Set[str] = set()
            _extract_direct_calls(stmt.body, callees)
            call_graph[stmt.name] = callees
        else:
            _extract_direct_calls(stmt, top_calls)
    if top_calls:
        call_graph["<top-level>"] = top_calls

    closure: Dict[str, Set[str]] = {
        name: set(eff.effects) for name, eff in direct.items()
    }
    for name in call_graph:
        closure.setdefault(name, set())

    changed = True
    while changed:
        changed = False
        for caller, callees in call_graph.items():
            cur = closure.setdefault(caller, set())
            before = len(cur)
            for callee in callees:
                if callee in closure:
                    cur.update(closure[callee])
            if len(cur) != before:
                changed = True

    return {name: EffectSet(frozenset(effs)) for name, effs in closure.items()}


__all__ = [
    "EFFECT_CAPABILITY_MAP",
    "MODULE_EFFECTS",
    "EffectSet",
    "infer_effects",
    "infer_effects_transitive",
    "MemoryFs",
    "FixedClock",
    "LiveClock",
    "SeededRandom",
    "CaptureConsole",
    "ServiceContainer",
    "current_services",
    "provide",
]
