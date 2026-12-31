"""Silica X incremental compilation cache.

Content-addressed SHA-256 cache storing verified `.sbc` bytecode chunks keyed
by source content hash, compiler version, and format version — inspired by
Blood's out-of-project incremental cache (`~/.cache/silica`).

Controlled via `SILICA_CACHE_DIR` env var (defaults to `~/.cache/silica`).
"""

import hashlib
import os
import shutil
import sys
import threading
import uuid
from typing import Optional

from .bytecode import FORMAT_MAJOR, FORMAT_MINOR, deserialize, serialize, verify_chunk

CACHE_VERSION = "silica-x-1"


def default_cache_dir() -> str:
    env = os.environ.get("SILICA_CACHE_DIR")
    if env:
        return env
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return os.path.join(xdg, "silica")
    return os.path.join(os.path.expanduser("~"), ".cache", "silica")


def compute_key(source: str, filename: str = "<source>", extra: str = "",
                deps: Optional[dict] = None) -> str:
    """Compute a deterministic cache key for source + versions + dependencies."""
    from . import __version__ as silica_version
    h = hashlib.sha256()
    h.update(CACHE_VERSION.encode("utf-8"))
    h.update(b"\0")
    h.update(silica_version.encode("utf-8"))
    h.update(b"\0")
    h.update(("%d.%d" % sys.version_info[:2]).encode("utf-8"))
    h.update(b"\0")
    h.update(("%d.%d" % (FORMAT_MAJOR, FORMAT_MINOR)).encode("utf-8"))
    h.update(b"\0")
    h.update(extra.encode("utf-8"))
    if deps:
        for dep_name in sorted(deps):
            h.update(b"\0")
            h.update(str(dep_name).encode("utf-8"))
            h.update(b"=")
            h.update(str(deps[dep_name]).encode("utf-8"))
    h.update(b"\0")
    h.update(source.encode("utf-8"))
    return h.hexdigest()


class CompilationCache:
    """Thread-safe disk cache for compiled Silica `.sbc` bytecode."""

    def __init__(self, cache_dir: Optional[str] = None):
        self.cache_dir = cache_dir or default_cache_dir()
        self.hits = 0
        self.misses = 0

    def _entry_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, key[:2], key + ".sbc")

    def get(self, key: str):
        """Return a verified `Chunk` on cache hit, or `None` on miss/corrupt."""
        path = self._entry_path(key)
        if not os.path.isfile(path):
            self.misses += 1
            return None
        try:
            with open(path, "rb") as handle:
                data = handle.read()
            chunk = deserialize(data, path)
            verify_chunk(chunk, path)
            self.hits += 1
            return chunk
        except Exception:
            self.misses += 1
            try:
                os.remove(path)
            except OSError:
                pass
            return None

    def put(self, key: str, chunk) -> str:
        """Persist a compiled `Chunk` atomically and return its path."""
        data = serialize(chunk)
        path = self._entry_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.tmp.%d.%d.%s" % (path, os.getpid(), threading.get_ident(), uuid.uuid4().hex)
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
        return path

    def stats(self) -> dict:
        total_files = 0
        total_bytes = 0
        if os.path.isdir(self.cache_dir):
            for root, _dirs, files in os.walk(self.cache_dir):
                for name in files:
                    if name.endswith(".sbc"):
                        total_files += 1
                        try:
                            total_bytes += os.path.getsize(os.path.join(root, name))
                        except OSError:
                            pass
        return {
            "cache_dir": self.cache_dir,
            "entries": total_files,
            "bytes": total_bytes,
            "hits": self.hits,
            "misses": self.misses,
        }

    def clear(self) -> int:
        """Remove all cached entries. Returns the number of entries removed."""
        info = self.stats()
        if os.path.isdir(self.cache_dir):
            shutil.rmtree(self.cache_dir, ignore_errors=True)
        self.hits = 0
        self.misses = 0
        return info["entries"]


__all__ = [
    "CACHE_VERSION",
    "default_cache_dir",
    "compute_key",
    "CompilationCache",
]
