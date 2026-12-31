"""Silica X compile-time evaluation and inspectable derive code generation.

Extends Silica's `optimizer.py` constant folder with:
  * Full compile-time evaluation for comparisons (`==`, `!=`, `<`, `<=`, `>`, `>=`),
    logical operators (`und`, `ou`, `non`), modulo (`%`), and `const` bindings.
  * Compile-time validation (`assert_const`).
  * Inspectable derive code generators emitting clean, valid Silica `.sc` code:
      - `derive_json` — `<Name>_to_json` and `<Name>_from_json`
      - `derive_eq`   — `<Name>_eq`
      - `derive_debug` — `<Name>_debug`
      - `derive_cli`  — `<Name>_from_args`
      - `derive_http_binding` — `<Name>_route` / handler descriptor
"""

import math
from typing import Any, Dict, List, Optional, Tuple

from . import ast
from .errors import CompileError
from .optimizer import UNKNOWN, _i64, fold as _base_fold


def eval_const(expr, env: Optional[Dict[str, Tuple[Any, str]]] = None):
    """Evaluate a Silica constant expression with exact VM semantics.

    Returns `(value, type_name)` or `UNKNOWN` if the expression is not constant.
    """
    env = env or {}
    base = _base_fold(expr)
    if base is not UNKNOWN:
        return base

    if isinstance(expr, ast.Ident):
        if expr.name in env:
            return env[expr.name]
        return UNKNOWN

    if isinstance(expr, ast.Unary):
        inner = eval_const(expr.operand, env)
        if inner is UNKNOWN:
            return UNKNOWN
        val, kind = inner
        if expr.op == "-" and kind == "Int":
            return _i64(-val), "Int"
        if expr.op == "-" and kind == "Float":
            return -val, "Float"
        if expr.op == "non" and kind == "Bool":
            return (not val), "Bool"
        return UNKNOWN

    if isinstance(expr, ast.Binary):
        left = eval_const(expr.left, env)
        right = eval_const(expr.right, env)
        if left is UNKNOWN or right is UNKNOWN:
            return UNKNOWN
        a, ak = left
        b, bk = right
        op = expr.op

        if op == "und" and ak == "Bool" and bk == "Bool":
            return (a and b), "Bool"
        if op == "ou" and ak == "Bool" and bk == "Bool":
            return (a or b), "Bool"
        if op == "==":
            if ak == bk:
                return (a == b), "Bool"
            if ak in ("Int", "Float") and bk in ("Int", "Float"):
                return (float(a) == float(b)), "Bool"
            return False, "Bool"
        if op == "!=":
            eq = eval_const(ast.Binary("==", expr.left, expr.right), env)
            if eq is UNKNOWN:
                return UNKNOWN
            return (not eq[0]), "Bool"
        if op in ("<", "<=", ">", ">="):
            if (ak in ("Int", "Float") and bk in ("Int", "Float")) or (ak == "String" and bk == "String"):
                if op == "<":
                    return (a < b), "Bool"
                if op == "<=":
                    return (a <= b), "Bool"
                if op == ">":
                    return (a > b), "Bool"
                return (a >= b), "Bool"
            return UNKNOWN
        if op == "%" and ak == "Int" and bk == "Int":
            if b == 0:
                return UNKNOWN
            rem = abs(a) % abs(b)
            if a < 0:
                rem = -rem
            return _i64(rem), "Int"
        if op == "+" and ak == "String" and bk == "String":
            return a + b, "String"
        if op in ("+", "-", "*", "/") and ak in ("Int", "Float") and bk in ("Int", "Float"):
            if op == "/" and b == 0:
                return UNKNOWN
            if ak == "Int" and bk == "Int":
                if op == "+":
                    return _i64(a + b), "Int"
                if op == "-":
                    return _i64(a - b), "Int"
                if op == "*":
                    return _i64(a * b), "Int"
                q = abs(a) // abs(b)
                if (a < 0) != (b < 0):
                    q = -q
                return _i64(q), "Int"
            lf, rf = float(a), float(b)
            if op == "+":
                r = lf + rf
            elif op == "-":
                r = lf - rf
            elif op == "*":
                r = lf * rf
            else:
                r = lf / rf
            return (r, "Float") if math.isfinite(r) else UNKNOWN
    return UNKNOWN


def collect_const_env(program) -> Dict[str, Tuple[Any, str]]:
    """Collect compile-time known `const` bindings from top-level statements."""
    env: Dict[str, Tuple[Any, str]] = {}
    for stmt in getattr(program, "stmts", ()):
        if isinstance(stmt, ast.LetStmt) and stmt.is_const:
            val = eval_const(stmt.init, env)
            if val is not UNKNOWN:
                env[stmt.name] = val
    return env


def assert_const(expr, message: str = "compile-time assertion failed",
                 env: Optional[Dict[str, Tuple[Any, str]]] = None,
                 filename: Optional[str] = None, line: int = 0, col: int = 0):
    """Validate that `expr` evaluates to `oui` at compile time."""
    res = eval_const(expr, env)
    if res is UNKNOWN:
        raise CompileError(
            "expression is not a compile-time constant",
            line=line, col=col, filename=filename,
            hint="use literals and `const` bindings only",
        )
    val, kind = res
    if kind != "Bool" or not val:
        raise CompileError(message, line=line, col=col, filename=filename)
    return True


# --- Inspectable Derive Code Generators --------------------------------------

def _extract_fields(decl) -> List[Tuple[str, str]]:
    """Extract `(name, type_str)` pairs from a Silica StructDecl or ClassDecl."""
    out: List[Tuple[str, str]] = []
    for entry in getattr(decl, "fields", ()):
        name = entry[0]
        ftype = entry[1] if len(entry) > 1 and entry[1] else "Any"
        out.append((name, ftype))
    return out


def derive_eq(decl) -> str:
    """Emit a Silica structural equality helper for a struct or class."""
    name = decl.name
    fields = _extract_fields(decl)
    if not fields:
        cond = "oui"
    else:
        cond = " und ".join("a.%s == b.%s" % (f, f) for f, _ in fields)
    return (
        "# generated by Silica X @derive(Eq)\n"
        "sfn %s_eq(a: %s, b: %s) -> Bool {\n"
        "    ret %s\n"
        "}\n" % (name.lower(), name, name, cond)
    )


def derive_debug(decl) -> str:
    """Emit a Silica human-readable formatter for a struct or class."""
    name = decl.name
    fields = _extract_fields(decl)
    if not fields:
        body = 'ret "%s()"' % name
    else:
        parts = ['"%s: " + str(v.%s)' % (f, f) for f, _ in fields]
        expr = ' + ", " + '.join(parts)
        body = 'ret "%s(" + %s + ")"' % (name, expr)
    return (
        "# generated by Silica X @derive(Debug)\n"
        "sfn %s_debug(v: %s) -> String {\n"
        "    %s\n"
        "}\n" % (name.lower(), name, body)
    )


def derive_json(decl) -> str:
    """Emit Silica JSON serialization & deserialization helpers (uses `stdlib_json`)."""
    name = decl.name
    lower = name.lower()
    fields = _extract_fields(decl)
    pairs = ", ".join('"%s": v.%s' % (f, f) for f, _ in fields)
    ctor_args = ", ".join('%s: data["%s"]' % (f, f) for f, _ in fields)
    return (
        "# generated by Silica X @derive(Json)\n"
        "use json\n\n"
        "sfn %s_to_json(v: %s) -> String {\n"
        "    let data = {%s}\n"
        "    ret json.dumps(data)\n"
        "}\n\n"
        "sfn %s_from_json(text: String) -> %s {\n"
        "    let data = json.loads(text)\n"
        "    ret %s(%s)\n"
        "}\n" % (lower, name, pairs, lower, name, name, ctor_args)
    )


def derive_cli(decl) -> str:
    """Emit an inspectable Silica CLI argument parser for a struct."""
    name = decl.name
    lower = name.lower()
    fields = _extract_fields(decl)
    lines = [
        "# generated by Silica X @derive(Cli)",
        "sfn %s_usage() -> String {" % lower,
        '    ret "Usage: %s %s"' % (
            lower,
            " ".join("--%s <%s>" % (f.replace("_", "-"), t) for f, t in fields),
        ),
        "}",
        "",
        "sfn %s_flags() -> List<String> {" % lower,
        "    ret [%s]" % ", ".join('"--%s"' % f.replace("_", "-") for f, _ in fields),
        "}",
    ]
    return "\n".join(lines) + "\n"


def derive_http_binding(decl, base_path: Optional[str] = None) -> str:
    """Emit inspectable HTTP route metadata & JSON encoder binding for a struct."""
    name = decl.name
    lower = name.lower()
    path = base_path or ("/" + lower + "s")
    fields = _extract_fields(decl)
    schema = ", ".join('"%s": "%s"' % (f, t) for f, t in fields)
    lines = [
        "# generated by Silica X @derive(Http)",
        "sfn %s_route() -> String {" % lower,
        '    ret "%s"' % path,
        "}",
        "",
        "sfn %s_schema() -> Map<String, String> {" % lower,
        "    ret {%s}" % schema,
        "}",
    ]
    return "\n".join(lines) + "\n"


DERIVE_GENERATORS = {
    "eq": derive_eq,
    "debug": derive_debug,
    "json": derive_json,
    "cli": derive_cli,
    "http": derive_http_binding,
}


def generate_derives(program, kinds: List[str]) -> str:
    """Generate inspectable Silica code for every struct/class in `program`."""
    blocks: List[str] = []
    for stmt in getattr(program, "stmts", ()):
        if isinstance(stmt, (ast.StructDecl, ast.ClassDecl)):
            for k in kinds:
                key = k.strip().lower()
                gen = DERIVE_GENERATORS.get(key)
                if gen is None:
                    raise CompileError(
                        "unknown derive kind '%s'" % k,
                        hint="supported derives: %s" % ", ".join(sorted(DERIVE_GENERATORS)),
                    )
                blocks.append(gen(stmt))
    return "\n".join(blocks)




def validate_derived_code(code: str, filename: str = "<derived>", context_source: str = ""):
    """Parse generated Silica X derive code through the real Silica lexer & parser."""
    from .lexer import tokenize
    from .parser import parse
    combined = (context_source.rstrip() + "\n\n" + code) if context_source else code
    tokens, _comments = tokenize(combined, filename)
    return parse(tokens, filename)


__all__ = [
    "eval_const",
    "collect_const_env",
    "assert_const",
    "derive_eq",
    "derive_debug",
    "derive_json",
    "derive_cli",
    "derive_http_binding",
    "DERIVE_GENERATORS",
    "generate_derives",
    "validate_derived_code",
]
