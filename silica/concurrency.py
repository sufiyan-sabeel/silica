"""Silica X structured concurrency primitives.

Inspired by Blood's structured task scopes, race, parallel execution, timeouts,
and deterministic task scheduler — implemented with zero external dependencies.

Guarantees:
  * A `TaskScope` never returns while child tasks are still running.
  * `race` cancels losing tasks and waits for them to stop before returning.
  * `parallel` collects ordered results and cancels siblings on error.
  * `with_timeout` enforces a deadline and cooperatively cancels timed-out work.
  * `DeterministicScheduler` provides reproducible virtual-time scheduling.
"""

import collections
import heapq
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Generic, List, Optional, Sequence, Tuple, TypeVar

T = TypeVar("T")


class TaskCancelled(BaseException):
    """Raised cooperatively when a task's cancellation token is triggered."""


class TaskTimeoutError(TimeoutError):
    """Raised when a task or scope exceeds its configured timeout."""


class ChannelClosedError(RuntimeError):
    """Raised when sending to or draining a closed channel."""


class CancellationToken:
    """Thread-safe cooperative cancellation token with parent propagation."""

    def __init__(self, parent: Optional["CancellationToken"] = None):
        self._event = threading.Event()
        self._reason: Optional[str] = None
        self._parent = parent

    def cancel(self, reason: str = "cancelled"):
        self._reason = reason
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        if self._event.is_set():
            return True
        if self._parent is not None and self._parent.is_cancelled:
            return True
        return False

    @property
    def reason(self) -> Optional[str]:
        if self._reason is not None:
            return self._reason
        if self._parent is not None:
            return self._parent.reason
        return None

    def check(self):
        if self.is_cancelled:
            raise TaskCancelled(self.reason or "cancelled")

    def wait(self, timeout: Optional[float] = None) -> bool:
        if self._parent is None:
            return self._event.wait(timeout)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.is_cancelled:
                return True
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._event.wait(min(remaining, 0.01))
            else:
                self._event.wait(0.01)


@dataclass
class TaskResult:
    value: Any = None
    error: Optional[BaseException] = None
    cancelled: bool = False


class Task:
    """Handle to a structured task launched inside a `TaskScope`."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    def __init__(self, fn: Callable, args: Tuple = (), name: str = "task",
                 token: Optional[CancellationToken] = None):
        self.name = name
        self.fn = fn
        self.args = args
        self.token = token or CancellationToken()
        self.state = self.PENDING
        self.result_value: Any = None
        self.error: Optional[BaseException] = None
        self._done = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _start(self):
        def runner():
            if self.token.is_cancelled:
                self.state = self.CANCELLED
                self._done.set()
                return
            self.state = self.RUNNING
            try:
                self.result_value = self.fn(*self.args)
                if self.token.is_cancelled:
                    self.state = self.CANCELLED
                else:
                    self.state = self.COMPLETED
            except TaskCancelled:
                self.state = self.CANCELLED
            except BaseException as exc:
                self.error = exc
                self.state = self.FAILED
            finally:
                self._done.set()

        self._thread = threading.Thread(target=runner, name="silica-task-%s" % self.name, daemon=True)
        self._thread.start()

    def cancel(self, reason: str = "cancelled"):
        self.token.cancel(reason)

    def join(self, timeout: Optional[float] = None) -> bool:
        finished = self._done.wait(timeout)
        if finished and self._thread is not None:
            self._thread.join(timeout=timeout)
        return finished

    def result(self, timeout: Optional[float] = None) -> Any:
        if not self.join(timeout=timeout):
            raise TaskTimeoutError("task '%s' did not finish in time" % self.name)
        if self.state == self.CANCELLED:
            raise TaskCancelled(self.token.reason or "cancelled")
        if self.error is not None:
            raise self.error
        return self.result_value


class TaskScope:
    """Structured task scope: all spawned tasks finish before `__exit__`."""

    def __init__(self, parent_token: Optional[CancellationToken] = None):
        self.token = CancellationToken(parent=parent_token)
        self.tasks: List[Task] = []

    def spawn(self, fn: Callable, *args, name: str = "task") -> Task:
        child_token = CancellationToken(parent=self.token)
        task = Task(fn, args=args, name=name, token=child_token)
        self.tasks.append(task)
        task._start()
        return task

    def cancel_all(self, reason: str = "scope cancelled"):
        self.token.cancel(reason)
        for task in self.tasks:
            task.cancel(reason)

    def __enter__(self) -> "TaskScope":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.cancel_all(str(exc_val) if exc_val else "parent failed")
        for task in self.tasks:
            task.join()
        return False


def parallel(fns: Sequence[Callable], timeout_ms: Optional[int] = None) -> List[Any]:
    """Run callables concurrently inside a structured scope, preserving result order."""
    deadline = None if timeout_ms is None else time.monotonic() + (timeout_ms / 1000.0)
    with TaskScope() as scope:
        tasks = [scope.spawn(fn, name="parallel-%d" % i) for i, fn in enumerate(fns)]
        results: List[Any] = []
        for task in tasks:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                results.append(task.result(timeout=remaining))
            except BaseException:
                scope.cancel_all("sibling failed")
                raise
        return results


def race(fns: Sequence[Callable], timeout_ms: Optional[int] = None) -> Any:
    """Run callables concurrently, return the first to finish, cancel & join losers."""
    if not fns:
        raise ValueError("race() requires at least one callable")
    done_event = threading.Event()
    lock = threading.Lock()
    winner: List[Tuple[bool, Any]] = []

    with TaskScope() as scope:
        def wrap(idx, fn):
            try:
                val = fn()
                with lock:
                    if not winner:
                        winner.append((True, val))
                        done_event.set()
                        scope.cancel_all("race won by %d" % idx)
            except TaskCancelled:
                pass
            except BaseException as exc:
                with lock:
                    if not winner:
                        winner.append((False, exc))
                        done_event.set()
                        scope.cancel_all("race failed in %d" % idx)

        for i, fn in enumerate(fns):
            scope.spawn(wrap, i, fn, name="race-%d" % i)

        timeout_s = None if timeout_ms is None else timeout_ms / 1000.0
        if not done_event.wait(timeout_s):
            scope.cancel_all("race timed out")
            raise TaskTimeoutError("race() timed out after %s ms" % timeout_ms)

    ok, payload = winner[0]
    if ok:
        return payload
    raise payload


def with_timeout(fn: Callable, timeout_ms: int) -> Any:
    """Run `fn` inside a structured scope with a strict millisecond timeout."""
    with TaskScope() as scope:
        task = scope.spawn(fn, name="timeout")
        try:
            return task.result(timeout=timeout_ms / 1000.0)
        except TaskTimeoutError:
            scope.cancel_all("timeout after %d ms" % timeout_ms)
            raise TaskTimeoutError("operation timed out after %d ms" % timeout_ms)


class Channel(Generic[T]):
    """Thread-safe FIFO channel (bounded when `capacity > 0`, unbounded when 0)."""

    def __init__(self, capacity: int = 0):
        self.capacity = max(0, int(capacity))
        self._items: Deque[T] = collections.deque()
        self._closed = False
        self._cond = threading.Condition()

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed

    def __len__(self) -> int:
        with self._cond:
            return len(self._items)

    def send(self, item: T, timeout: Optional[float] = None):
        with self._cond:
            deadline = None if timeout is None else time.monotonic() + timeout
            while self.capacity > 0 and len(self._items) >= self.capacity and not self._closed:
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TaskTimeoutError("channel send timed out")
                    self._cond.wait(rem)
                else:
                    self._cond.wait()
            if self._closed:
                raise ChannelClosedError("cannot send on closed channel")
            self._items.append(item)
            self._cond.notify_all()

    def try_send(self, item: T) -> bool:
        with self._cond:
            if self._closed:
                return False
            if self.capacity > 0 and len(self._items) >= self.capacity:
                return False
            self._items.append(item)
            self._cond.notify_all()
            return True

    def recv(self, timeout: Optional[float] = None) -> T:
        with self._cond:
            deadline = None if timeout is None else time.monotonic() + timeout
            while not self._items:
                if self._closed:
                    raise ChannelClosedError("channel is closed and empty")
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TaskTimeoutError("channel recv timed out")
                    self._cond.wait(rem)
                else:
                    self._cond.wait()
            item = self._items.popleft()
            self._cond.notify_all()
            return item

    def try_recv(self) -> Tuple[bool, Optional[T]]:
        with self._cond:
            if not self._items:
                return False, None
            item = self._items.popleft()
            self._cond.notify_all()
            return True, item


class DeterministicScheduler:
    """Virtual-time deterministic scheduler for reproducible concurrency tests.

    Tasks are ordered strictly by `(virtual_time_ms, sequence_id)` so races
    and timeouts behave identically on every run.
    """

    def __init__(self):
        self.now_ms: int = 0
        self._seq: int = 0
        self._heap: List[Tuple[int, int, str, Callable]] = []

    def schedule(self, delay_ms: int, fn: Callable, name: str = "job"):
        self._seq += 1
        when = self.now_ms + max(0, int(delay_ms))
        heapq.heappush(self._heap, (when, self._seq, name, fn))

    def race(self, branches: Sequence[Tuple[int, Callable]]) -> Any:
        """Deterministically run the branch with the earliest virtual completion time."""
        if not branches:
            raise ValueError("race() requires at least one branch")
        start = self.now_ms
        best = None
        for idx, (delay_ms, fn) in enumerate(branches):
            key = (start + max(0, int(delay_ms)), idx)
            if best is None or key < best[0]:
                best = (key, fn)
        self.now_ms = best[0][0]
        return best[1]()

    def run_all(self) -> List[Tuple[str, int, Any]]:
        results: List[Tuple[str, int, Any]] = []
        while self._heap:
            when, _seq, name, fn = heapq.heappop(self._heap)
            self.now_ms = when
            results.append((name, when, fn()))
        return results


__all__ = [
    "TaskCancelled",
    "TaskTimeoutError",
    "ChannelClosedError",
    "CancellationToken",
    "Task",
    "TaskScope",
    "parallel",
    "race",
    "with_timeout",
    "Channel",
    "DeterministicScheduler",
]
