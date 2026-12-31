"""Silica X advanced type system extensions (additive, backward-compatible).

Adds optional Blood-inspired type capabilities on top of Silica's existing
string-based type representation in `silica.types`:

* Union types (`Int | String`, `Option<T>` patterns)
* Intersection types (`Numeric & Orderable`)
* Refinement types (`Int where x > 0`, `String where len(x) > 0`)
* Extended generic constraints (`Hashable`, `Displayable`, `Comparable`)
* Pattern-matching exhaustiveness verification
* Rich type diagnostic helpers with concrete suggestions

All existing Silica type rules remain unchanged. Nothing here invalidates
legacy Silica type annotations or declarations.
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import types as base_types
from .errors import SilicaTypeError

# Extended Silica X constraint table (superset of silica.types.KINDS).
EXTENDED_KINDS: Dict[str, Tuple[str, ...]] = {
    **base_types.KINDS,
    "Hashable": ("Int", "Bool", "String", "Unit"),
    "Displayable": ("Int", "Float", "Bool", "String", "List", "Map", "Unit"),
    "Comparable": ("Int", "Float", "Bool", "String"),
}


@dataclass(frozen=True)
class UnionType:
    """Represents `A | B | ...` — a value matching at least one member type."""
    members: Tuple[str, ...]

    def __str__(self) -> str:
        return " | ".join(self.members)


@dataclass(frozen=True)
class IntersectionType:
    """Represents `A & B & ...` — a value satisfying every member type/constraint."""
    members: Tuple[str, ...]

    def __str__(self) -> str:
        return " & ".join(self.members)


@dataclass(frozen=True)
class RefinementType:
    """Represents `Base where <predicate>` — a base type constrained by a predicate."""
    base: str
    var: str
    predicate: str

    def __str__(self) -> str:
        return "%s where %s" % (self.base, self.predicate)


def parse_type_x(text: str):
    """Parse a Silica or Silica X type expression.

    Returns:
      - `RefinementType` for `Int where x > 0`
      - `UnionType` for `Int | String`
      - `IntersectionType` for `Numeric & Orderable`
      - normalized string `str` for any standard Silica type (`Int`, `List<Int>`)
    """
    if not isinstance(text, str):
        raise base_types.TypeError_("a type must be a string")
    raw = text.strip()
    if not raw:
        raise base_types.TypeError_("a type cannot be empty")

    # Refinement: `<base> where <predicate>`
    if " where " in raw:
        head, pred = raw.split(" where ", 1)
        head = head.strip()
        pred = pred.strip()
        if not head or not pred:
            raise base_types.TypeError_("invalid refinement type %r" % raw)
        # Validate base type
        base_types.parse(head)
        var = _infer_predicate_var(pred)
        return RefinementType(base=head, var=var, predicate=pred)

    # Union: `A | B` (top-level only, not inside <>)
    union_parts = _split_top_level(raw, "|")
    if len(union_parts) > 1:
        members = _dedup_preserve(p.strip() for p in union_parts)
        for m in members:
            base_types.parse(m)
        if len(members) == 1:
            return members[0]
        return UnionType(tuple(members))

    # Intersection: `A & B` (top-level only, not inside <>)
    inter_parts = _split_top_level(raw, "&")
    if len(inter_parts) > 1:
        members = _dedup_preserve(p.strip() for p in inter_parts)
        for m in members:
            if m not in EXTENDED_KINDS:
                base_types.parse(m)
        if len(members) == 1:
            return members[0]
        return IntersectionType(tuple(members))

    # Standard Silica type — preserve exact behavior.
    node = base_types.parse(raw)
    return base_types.render(node)


def _split_top_level(text: str, sep: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def _dedup_preserve(items: Iterable[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if not item:
            raise base_types.TypeError_("empty member in compound type")
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _infer_predicate_var(predicate: str) -> str:
    """Best-effort extraction of the primary variable name in a refinement predicate."""
    token = []
    for ch in predicate:
        if ch.isalnum() or ch == "_":
            token.append(ch)
        elif token:
            word = "".join(token)
            if word not in ("non", "und", "ou", "oui", "nein", "len", "abs"):
                if not word[0].isdigit():
                    return word
            token = []
    if token:
        word = "".join(token)
        if not word[0].isdigit():
            return word
    return "value"


def satisfies_x(concrete: str, constraint: str) -> bool:
    """Check whether `concrete` satisfies a Silica or Silica X constraint.

    Supports:
      - Standard Silica constraints (`Numeric`, `Orderable`, `Equatable`, `Any`)
      - Silica X constraints (`Hashable`, `Displayable`, `Comparable`)
      - Intersection constraints (`Numeric & Orderable`)
      - Union types (`Int | String`)
    """
    if constraint in (None, "", "Any"):
        return True
    parsed = parse_type_x(constraint)
    if isinstance(parsed, IntersectionType):
        return all(satisfies_x(concrete, m) for m in parsed.members)
    if isinstance(parsed, UnionType):
        return any(is_subtype_x(concrete, m) for m in parsed.members)
    if isinstance(parsed, RefinementType):
        return is_subtype_x(concrete, parsed.base)
    if parsed in EXTENDED_KINDS:
        allowed = EXTENDED_KINDS[parsed]
        if parsed == "Any":
            return True
        try:
            name = base_types.base(concrete)
        except base_types.TypeError_:
            return False
        return name in allowed
    return is_subtype_x(concrete, parsed)


def is_subtype_x(actual: str, expected: str) -> bool:
    """Conservative, sound subtype relation for Silica X types."""
    if expected == "Any" or actual == expected:
        return True
    a = parse_type_x(actual)
    e = parse_type_x(expected)

    if isinstance(a, RefinementType):
        if isinstance(e, RefinementType):
            return a.base == e.base and a.predicate == e.predicate
        return is_subtype_x(a.base, expected)

    if isinstance(e, UnionType):
        if isinstance(a, UnionType):
            return all(is_subtype_x(m, expected) for m in a.members)
        return any(is_subtype_x(actual, m) for m in e.members)

    if isinstance(a, UnionType):
        return all(is_subtype_x(m, expected) for m in a.members)

    if isinstance(e, IntersectionType):
        return all(satisfies_x(actual, m) for m in e.members)

    if isinstance(a, str) and isinstance(e, str):
        try:
            return base_types.base(a) == e and e in ("List", "Map")
        except base_types.TypeError_:
            return False
    return False


def check_refinement_value(value, refinement: RefinementType,
                           predicate_fn: Optional[Callable] = None,
                           filename: Optional[str] = None,
                           line: int = 0, col: int = 0):
    """Validate a concrete value against a `RefinementType`.

    When `predicate_fn` is provided, it is called with `value`. Otherwise a
    safe restricted evaluator handles common numeric/string predicates
    (`x > 0`, `x >= 0 und x <= 100`, `len(x) > 0`, `x != ""`).
    """
    actual_type = _python_to_silica_type(value)
    if not is_subtype_x(actual_type, refinement.base):
        raise SilicaTypeError(
            "expected %s for refinement '%s', got %s"
            % (refinement.base, refinement, actual_type),
            line=line, col=col, filename=filename,
            hint="ensure the value matches base type %s" % refinement.base,
        )

    if predicate_fn is not None:
        ok = bool(predicate_fn(value))
    else:
        ok = _eval_safe_predicate(refinement.predicate, refinement.var, value)

    if not ok:
        raise SilicaTypeError(
            "value %r violates refinement '%s'" % (value, refinement),
            line=line, col=col, filename=filename,
            hint="adjust the value so '%s' evaluates to oui" % refinement.predicate,
        )
    return value


def _python_to_silica_type(value) -> str:
    if value is None:
        return "Unit"
    if isinstance(value, bool):
        return "Bool"
    if isinstance(value, int):
        return "Int"
    if isinstance(value, float):
        return "Float"
    if isinstance(value, str):
        return "String"
    if isinstance(value, list):
        return "List"
    if isinstance(value, dict):
        return "Map"
    return "Any"


def _eval_safe_predicate(predicate: str, var: str, value) -> bool:
    """Safely evaluate a Silica refinement predicate without arbitrary exec."""
    expr = predicate
    # Translate Silica boolean operators to Python equivalents cleanly.
    tokens = []
    i = 0
    n = len(expr)
    in_str = None
    while i < n:
        ch = expr[i]
        if in_str:
            tokens.append(ch)
            if ch == in_str and (i == 0 or expr[i - 1] != "\\"):
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            tokens.append(ch)
            i += 1
            continue
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (expr[i].isalnum() or expr[i] == "_"):
                i += 1
            word = expr[start:i]
            if word == "und":
                tokens.append("and")
            elif word == "ou":
                tokens.append("or")
            elif word == "non":
                tokens.append("not")
            elif word == "oui":
                tokens.append("True")
            elif word == "nein":
                tokens.append("False")
            else:
                tokens.append(word)
            continue
        tokens.append(ch)
        i += 1

    py_expr = "".join(tokens)
    env = {var: value, "len": len, "abs": abs, "min": min, "max": max}
    try:
        return bool(eval(py_expr, {"__builtins__": {}}, env))
    except Exception as exc:
        raise SilicaTypeError(
            "cannot evaluate refinement predicate '%s': %s" % (predicate, exc),
            hint="use simple expressions with comparisons, und/ou/non, len(), abs()",
        )


@dataclass(frozen=True)
class ExhaustivenessReport:
    """Result of checking whether a match/branch covers all expected variants."""
    exhaustive: bool
    missing: Tuple[str, ...]
    unreachable: Tuple[str, ...] = ()

    def raise_if_incomplete(self, subject_type: str, filename: Optional[str] = None,
                            line: int = 0, col: int = 0):
        if not self.exhaustive:
            raise SilicaTypeError(
                "non-exhaustive match on %s; missing: %s"
                % (subject_type, ", ".join(self.missing)),
                line=line, col=col, filename=filename,
                hint="add arms for %s or a wildcard '_' arm"
                     % ", ".join(self.missing),
            )


def check_exhaustiveness(expected_cases: Sequence[str],
                         covered_cases: Sequence[str]) -> ExhaustivenessReport:
    """Verify that `covered_cases` covers every case in `expected_cases`.

    A wildcard `"_"` in `covered_cases` makes the match exhaustive; any cases
    listed after a wildcard are flagged as unreachable.
    """
    expected = list(_dedup_preserve(expected_cases))
    seen: Set[str] = set()
    unreachable: List[str] = []
    wildcard_seen = False

    for case in covered_cases:
        if wildcard_seen:
            unreachable.append(case)
            continue
        if case == "_":
            wildcard_seen = True
            continue
        if case in seen:
            unreachable.append(case)
        seen.add(case)

    if wildcard_seen:
        return ExhaustivenessReport(True, (), tuple(unreachable))
    missing = tuple(c for c in expected if c not in seen)
    return ExhaustivenessReport(len(missing) == 0, missing, tuple(unreachable))


def format_type_suggestion(actual: str, expected: str) -> str:
    """Produce a helpful, Silica-native suggestion when types do not match."""
    if actual == "Float" and expected == "Int":
        return "convert with int(value)"
    if actual == "Int" and expected == "Float":
        return "convert with float(value)"
    if actual in ("Int", "Float", "Bool") and expected == "String":
        return "convert with str(value)"
    if actual == "String" and expected == "Int":
        return "parse with int(value)"
    if expected in EXTENDED_KINDS:
        allowed = ", ".join(EXTENDED_KINDS[expected])
        return "%s accepts: %s" % (expected, allowed)
    return "expected %s, got %s" % (expected, actual)


__all__ = [
    "EXTENDED_KINDS",
    "UnionType",
    "IntersectionType",
    "RefinementType",
    "ExhaustivenessReport",
    "parse_type_x",
    "satisfies_x",
    "is_subtype_x",
    "check_refinement_value",
    "check_exhaustiveness",
    "format_type_suggestion",
]
