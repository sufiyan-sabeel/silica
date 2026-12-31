"""Silica X modern testing framework.

Blood-inspired capabilities adapted for Silica:
  * Property-based testing with deterministic seed replay
  * Automatic minimal-counterexample shrinking (int, str, list)
  * Structured test fixtures with guaranteed cleanup
  * Rich assertion diagnostics with diffs
  * Micro-benchmark helper with warmup and statistics
"""

import random
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Sequence, Tuple


class PropertyFailure(AssertionError):
    """Raised when a property test fails, carrying the shrunk counterexample."""

    def __init__(self, name: str, seed: int, original_input: Any,
                 shrunk_input: Any, error: BaseException, attempts: int):
        self.name = name
        self.seed = seed
        self.original_input = original_input
        self.shrunk_input = shrunk_input
        self.error = error
        self.attempts = attempts
        msg = (
            "property '%s' failed (seed=%d, attempts=%d)\n"
            "  original : %r\n"
            "  shrunk   : %r\n"
            "  error    : %s\n"
            "  replay   : seed=%d"
            % (name, seed, attempts, original_input, shrunk_input, error, seed)
        )
        super().__init__(msg)


def shrink_value(value: Any) -> List[Any]:
    """Generate simpler candidate values for shrinking a failing counterexample."""
    candidates: List[Any] = []
    if isinstance(value, bool):
        if value:
            candidates.append(False)
        return candidates
    if isinstance(value, int):
        if value == 0:
            return []
        candidates.append(0)
        if value < 0:
            candidates.append(-value)
        step = value
        while abs(step) > 1:
            step = step // 2 if step > 0 else -((-step) // 2)
            if step != value and step not in candidates:
                candidates.append(step)
        neighbor = value - 1 if value > 0 else value + 1
        if neighbor not in candidates:
            candidates.append(neighbor)
        return candidates
    if isinstance(value, str):
        if not value:
            return []
        candidates.append("")
        half = len(value) // 2
        if half > 0:
            candidates.append(value[:half])
            candidates.append(value[half:])
        if len(value) > 1:
            candidates.append(value[:-1])
            candidates.append(value[1:])
        return candidates
    if isinstance(value, list):
        if not value:
            return []
        candidates.append([])
        half = len(value) // 2
        if half > 0:
            candidates.append(value[:half])
            candidates.append(value[half:])
        if len(value) > 1:
            candidates.append(value[:-1])
            candidates.append(value[1:])
        # Shrink individual elements
        for idx, item in enumerate(value[:8]):
            for sub in shrink_value(item)[:2]:
                copy = list(value)
                copy[idx] = sub
                candidates.append(copy)
        return candidates
    return candidates


def check_property(name: str, generator: Callable[[random.Random], Any],
                   predicate: Callable[[Any], Any],
                   iterations: int = 100, seed: int = 0,
                   max_shrinks: int = 64) -> int:
    """Run a deterministic property test and shrink any counterexample found."""
    rng = random.Random(seed)
    for attempt in range(1, iterations + 1):
        sample = generator(rng)
        try:
            result = predicate(sample)
            if result is False:
                raise AssertionError("property returned False for %r" % (sample,))
        except BaseException as exc:
            shrunk, final_err = _shrink(sample, predicate, exc, max_shrinks)
            raise PropertyFailure(name, seed, sample, shrunk, final_err, attempt)
    return iterations


def _shrink(value: Any, predicate: Callable[[Any], Any],
            initial_error: BaseException, max_shrinks: int) -> Tuple[Any, BaseException]:
    best = value
    best_err = initial_error
    steps = 0
    improved = True
    while improved and steps < max_shrinks:
        improved = False
        for candidate in shrink_value(best):
            steps += 1
            if steps > max_shrinks:
                break
            try:
                res = predicate(candidate)
                if res is False:
                    best = candidate
                    best_err = AssertionError("property returned False for %r" % (candidate,))
                    improved = True
                    break
            except BaseException as exc:
                best = candidate
                best_err = exc
                improved = True
                break
    return best, best_err


def assert_eq(actual: Any, expected: Any, message: str = ""):
    """Assert equality with a clear expected/actual diagnostic."""
    if actual != expected:
        prefix = (message + ": ") if message else ""
        raise AssertionError(
            "%sassertion failed\n  expected: %r\n  actual  : %r"
            % (prefix, expected, actual)
        )


def assert_raises(exc_type, fn: Callable, *args, **kwargs):
    """Assert that calling `fn(*args, **kwargs)` raises `exc_type`."""
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError("expected %s to be raised, but no exception occurred" % exc_type.__name__)


class Fixture:
    """Reusable setup/teardown context manager for structured tests."""

    def __init__(self, setup: Callable[[], Any], teardown: Optional[Callable[[Any], None]] = None):
        self._setup = setup
        self._teardown = teardown
        self.value = None

    def __enter__(self):
        self.value = self._setup()
        return self.value

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._teardown is not None:
            self._teardown(self.value)
        return False


@dataclass
class BenchResult:
    name: str
    runs: int
    min_ms: float
    median_ms: float
    max_ms: float


def benchmark(name: str, fn: Callable, warmup: int = 1, runs: int = 5) -> BenchResult:
    """Measure a callable with warmup and min/median/max millisecond statistics."""
    for _ in range(max(0, warmup)):
        fn()
    samples: List[float] = []
    for _ in range(max(1, runs)):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return BenchResult(
        name=name,
        runs=len(samples),
        min_ms=min(samples),
        median_ms=statistics.median(samples),
        max_ms=max(samples),
    )


__all__ = [
    "PropertyFailure",
    "shrink_value",
    "check_property",
    "assert_eq",
    "assert_raises",
    "Fixture",
    "BenchResult",
    "benchmark",
]
