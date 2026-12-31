"""Silica X CLI subcommands (additive, zero impact on existing commands).

Commands:
  silica ownership <file.sc>                   opt-in ownership & borrow analysis
  silica effects <file.sc>                     infer required effects & capabilities
  silica derive <file.sc> --kind json,eq,...   emit inspectable Silica derive code
  silica cache [info|clear]                    inspect or clear incremental cache
  silica x                                     show Silica X feature overview
"""

import sys

from .cache import CompilationCache
from .comptime import DERIVE_GENERATORS, generate_derives
from .effects import infer_effects_transitive as infer_effects
from .engine import read_source_file
from .errors import SilicaError
from .lexer import tokenize
from .ownership import check_ownership
from .parser import parse


def _fail(message: str, code: int = 1) -> int:
    sys.stderr.write(message.rstrip("\n") + "\n")
    return code


def _parse_file(path: str):
    source = read_source_file(path)
    tokens, _comments = tokenize(source, path)
    return parse(tokens, path)


def cmd_ownership(args):
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write("usage: silica ownership <file.sc>\n")
        return 0 if args else 2
    path = args[0]
    try:
        program = _parse_file(path)
    except SilicaError as err:
        err.with_file(path)
        return _fail(err.format())
    diagnostics = check_ownership(program, filename=path)
    if not diagnostics:
        sys.stdout.write("%s: ownership check ok (0 issues)\n" % path)
        return 0
    for err in diagnostics:
        err.with_file(path)
        sys.stderr.write(err.format() + "\n")
    return 1


def cmd_effects(args):
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write("usage: silica effects <file.sc>\n")
        return 0 if args else 2
    path = args[0]
    try:
        program = _parse_file(path)
    except SilicaError as err:
        err.with_file(path)
        return _fail(err.format())
    inferred = infer_effects(program)
    for scope, eff_set in inferred.items():
        if eff_set.is_pure():
            sys.stdout.write("  %-24s pure\n" % scope)
        else:
            caps = eff_set.required_capabilities()
            cap_note = ("  [caps: %s]" % ", ".join(caps)) if caps else ""
            sys.stdout.write(
                "  %-24s %s%s\n"
                % (scope, ", ".join(sorted(eff_set.effects)), cap_note)
            )
    return 0


def cmd_derive(args):
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write(
            "usage: silica derive <file.sc> [--kind %s]\n"
            % ",".join(sorted(DERIVE_GENERATORS))
        )
        return 0 if args else 2
    path = args[0]
    kinds = ["eq", "debug", "json"]
    if "--kind" in args:
        idx = args.index("--kind")
        if idx + 1 >= len(args):
            return _fail("error: --kind needs a comma-separated list", 2)
        kinds = [k.strip() for k in args[idx + 1].split(",") if k.strip()]
    try:
        program = _parse_file(path)
        code = generate_derives(program, kinds)
    except SilicaError as err:
        err.with_file(path)
        return _fail(err.format())
    if not code.strip():
        sys.stdout.write("# no struct or class declarations found in %s\n" % path)
        return 0
    sys.stdout.write(code)
    return 0


def cmd_cache(args):
    sub = args[0] if args else "info"
    cache = CompilationCache()
    if sub == "info":
        st = cache.stats()
        sys.stdout.write("Silica X incremental compilation cache\n")
        sys.stdout.write("  dir     : %s\n" % st["cache_dir"])
        sys.stdout.write("  entries : %d\n" % st["entries"])
        sys.stdout.write("  bytes   : %d\n" % st["bytes"])
        return 0
    if sub == "clear":
        removed = cache.clear()
        sys.stdout.write("cleared %d cached entries\n" % removed)
        return 0
    return _fail("usage: silica cache [info|clear]", 2)


def cmd_x(_args):
    sys.stdout.write(
        "Silica X — Advanced Systems Evolution (100% backward-compatible with Silica)\n"
        "  silica ownership <file.sc>    opt-in move/borrow/drop static checker\n"
        "  silica effects <file.sc>      inferred effect & capability report\n"
        "  silica derive <file.sc>       inspectable codegen (eq, debug, json, cli, http)\n"
        "  silica cache [info|clear]     SHA-256 incremental compilation cache\n"
        "  silica lsp                    JSON-RPC 2.0 Language Server over stdio\n"
        "  Modules: types_x, ownership, effects, concurrency, comptime, testing_x, cache\n"
    )
    return 0




def cmd_lsp(_args):
    from .lsp import SilicaLSPServer
    return SilicaLSPServer().serve_forever()

COMMANDS_X = {
    "ownership": cmd_ownership,
    "effects": cmd_effects,
    "derive": cmd_derive,
    "cache": cmd_cache,
    "x": cmd_x,
    "lsp": cmd_lsp,
}

__all__ = ["COMMANDS_X", "cmd_ownership", "cmd_effects", "cmd_derive", "cmd_cache", "cmd_x", "cmd_lsp"]
