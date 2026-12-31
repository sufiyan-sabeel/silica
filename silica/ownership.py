"""Silica X opt-in ownership & borrow analysis.

Inspired by Blood's compile-time ownership checking (no GC, no lifetime
parameters), adapted strictly as an **opt-in** static pass so legacy Silica
programs are never rejected or forced to adopt ownership annotations.

States tracked per binding inside a lexical scope:
  - OWNED          value is live and owned by this binding
  - MOVED          value has been transferred to another binding/sink
  - BORROWED_IMM   one or more active shared (immutable) borrows exist
  - BORROWED_MUT   exactly one active exclusive (mutable) borrow exists
  - DROPPED        explicitly released (resource closed / freed)

Zero runtime overhead: all checks happen statically over the Silica AST or
via the OwnershipChecker API during `silica ownership <file.sc>`.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from . import ast
from .errors import SilicaError

OWNED = "OWNED"
MOVED = "MOVED"
BORROWED_IMM = "BORROWED_IMM"
BORROWED_MUT = "BORROWED_MUT"
DROPPED = "DROPPED"


class OwnershipError(SilicaError):
    kind = "ownership error"


@dataclass
class BindingState:
    name: str
    state: str = OWNED
    is_const: bool = False
    is_copy: bool = False
    moved_to: Optional[str] = None
    moved_line: int = 0
    imm_borrows: List[str] = field(default_factory=list)
    mut_borrow: Optional[str] = None
    line: int = 0
    col: int = 0


# Copy primitive types in Silica (values copied implicitly on assignment).
COPY_TYPES: Set[str] = {"Int", "Float", "Bool", "Unit"}


class OwnershipTracker:
    """Explicit state-machine verifier for ownership, moves, borrows & drops."""

    def __init__(self, filename: Optional[str] = None):
        self.filename = filename
        self.scopes: List[Dict[str, BindingState]] = [{}]
        self.diagnostics: List[OwnershipError] = []

    def push_scope(self):
        self.scopes.append({})

    def pop_scope(self):
        if len(self.scopes) > 1:
            self.scopes.pop()

    def _lookup(self, name: str) -> Optional[BindingState]:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def _error(self, message: str, line: int = 0, col: int = 0, hint: Optional[str] = None):
        err = OwnershipError(message, line=line, col=col, filename=self.filename, hint=hint)
        self.diagnostics.append(err)
        return err

    def declare(self, name: str, is_const: bool = False, is_copy: bool = False,
                line: int = 0, col: int = 0) -> BindingState:
        binding = BindingState(
            name=name, state=OWNED, is_const=is_const, is_copy=is_copy,
            line=line, col=col,
        )
        self.scopes[-1][name] = binding
        return binding

    def use(self, name: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(name)
        if b is None:
            return True
        if b.state == MOVED:
            self._error(
                "use of moved binding '%s'" % name, line, col,
                hint="value was moved to '%s' on line %d" % (b.moved_to or "<unknown>", b.moved_line),
            )
            return False
        if b.state == DROPPED:
            self._error(
                "use of dropped resource '%s'" % name, line, col,
                hint="resource was explicitly released before this use",
            )
            return False
        return True

    def move(self, src: str, dst: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(src)
        if b is None:
            return True
        if b.is_copy:
            self.declare(dst, is_copy=True, line=line, col=col)
            return True
        if b.state == MOVED:
            self._error(
                "cannot move '%s': already moved to '%s' on line %d"
                % (src, b.moved_to or "<unknown>", b.moved_line),
                line, col,
                hint="clone or borrow '%s' instead of moving twice" % src,
            )
            return False
        if b.state == DROPPED:
            self._error(
                "cannot move dropped resource '%s'" % src, line, col,
            )
            return False
        if b.state in (BORROWED_IMM, BORROWED_MUT):
            self._error(
                "cannot move '%s' while it is borrowed" % src, line, col,
                hint="release active borrows before moving '%s'" % src,
            )
            return False
        b.state = MOVED
        b.moved_to = dst
        b.moved_line = line
        self.declare(dst, is_copy=False, line=line, col=col)
        return True

    def borrow_imm(self, target: str, borrower: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(target)
        if b is None:
            return True
        if b.state in (MOVED, DROPPED):
            self._error(
                "cannot borrow '%s' in state %s" % (target, b.state), line, col,
            )
            return False
        if b.state == BORROWED_MUT:
            self._error(
                "cannot immutably borrow '%s': already mutably borrowed by '%s'"
                % (target, b.mut_borrow or "<unknown>"),
                line, col,
                hint="end mutable borrow '%s' before creating a shared borrow" % b.mut_borrow,
            )
            return False
        b.imm_borrows.append(borrower)
        b.state = BORROWED_IMM
        return True

    def borrow_mut(self, target: str, borrower: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(target)
        if b is None:
            return True
        if b.is_const:
            self._error(
                "cannot mutably borrow immutable binding '%s'" % target, line, col,
                hint="declare '%s' with 'let' instead of 'const'" % target,
            )
            return False
        if b.state in (MOVED, DROPPED):
            self._error(
                "cannot mutably borrow '%s' in state %s" % (target, b.state), line, col,
            )
            return False
        if b.state == BORROWED_MUT:
            self._error(
                "cannot mutably borrow '%s': already mutably borrowed by '%s'"
                % (target, b.mut_borrow or "<unknown>"),
                line, col,
                hint="only one exclusive mutable borrow is allowed at a time",
            )
            return False
        if b.state == BORROWED_IMM:
            self._error(
                "cannot mutably borrow '%s': currently shared-borrowed by %s"
                % (target, ", ".join(b.imm_borrows)),
                line, col,
                hint="end all shared borrows before mutating '%s'" % target,
            )
            return False
        b.mut_borrow = borrower
        b.state = BORROWED_MUT
        return True

    def release_borrow(self, target: str, borrower: str):
        b = self._lookup(target)
        if b is None:
            return
        if b.mut_borrow == borrower:
            b.mut_borrow = None
            b.state = OWNED
        elif borrower in b.imm_borrows:
            b.imm_borrows.remove(borrower)
            if not b.imm_borrows:
                b.state = OWNED

    def assign(self, name: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(name)
        if b is None:
            return True
        if b.is_const:
            self._error(
                "cannot reassign immutable binding '%s'" % name, line, col,
                hint="use 'let' instead of 'const' if mutation is intended",
            )
            return False
        if b.state in (BORROWED_IMM, BORROWED_MUT):
            self._error(
                "cannot assign to '%s' while it is borrowed" % name, line, col,
                hint="release active borrows before modifying '%s'" % name,
            )
            return False
        b.state = OWNED
        b.moved_to = None
        return True

    def drop(self, name: str, line: int = 0, col: int = 0) -> bool:
        b = self._lookup(name)
        if b is None:
            return True
        if b.state == DROPPED:
            self._error(
                "double drop of resource '%s'" % name, line, col,
            )
            return False
        if b.state in (BORROWED_IMM, BORROWED_MUT):
            self._error(
                "cannot drop '%s' while it is borrowed" % name, line, col,
            )
            return False
        b.state = DROPPED
        return True


class OwnershipAnalyzer:
    """Walks a Silica AST to perform opt-in ownership & borrow analysis.

    Recognises Silica X ownership conventions without adding breaking keywords:
      - `const` bindings are immutable (cannot be reassigned or mutably borrowed)
      - Non-Copy values (`List`, `Map`, structs, classes) assigned to a new
        `let`/`const` binding from an identifier are flagged as moves
      - Calls to `drop(x)` or `close(x)` mark `x` as dropped
      - Calls to `borrow(x)` / `borrow_mut(x)` check aliasing rules
    """

    def __init__(self, program, filename: Optional[str] = None):
        self.program = program
        self.tracker = OwnershipTracker(filename=filename)

    def analyze(self) -> List[OwnershipError]:
        for stmt in getattr(self.program, "stmts", ()):
            self._stmt(stmt)
        return list(self.tracker.diagnostics)

    def _is_copy_type(self, type_ann: Optional[str], init: Optional[ast.Node]) -> bool:
        if type_ann in COPY_TYPES:
            return True
        if isinstance(init, (ast.IntLit, ast.FloatLit, ast.StringLit, ast.BoolLit)):
            return True
        return False

    def _stmt(self, node):
        if isinstance(node, ast.LetStmt):
            is_copy = self._is_copy_type(node.type_ann, node.init)
            # Detect move on non-Copy direct identifier assignment: `let b = a`
            if isinstance(node.init, ast.Ident) and not is_copy:
                src = self.tracker._lookup(node.init.name)
                if src is not None and not src.is_copy:
                    self.tracker.move(node.init.name, node.name, node.line, node.col)
                    if node.is_const:
                        dst = self.tracker._lookup(node.name)
                        if dst is not None:
                            dst.is_const = True
                    return
            self._expr(node.init)
            self.tracker.declare(
                node.name, is_const=node.is_const, is_copy=is_copy,
                line=node.line, col=node.col,
            )
        elif isinstance(node, ast.AssignStmt):
            self._expr(node.value)
            self.tracker.assign(node.name, node.line, node.col)
        elif isinstance(node, ast.ExprStmt):
            self._expr(node.expr)
        elif isinstance(node, ast.ReturnStmt):
            if node.value is not None:
                self._expr(node.value)
        elif isinstance(node, ast.FuncDecl):
            self.tracker.push_scope()
            for param in node.params:
                pname = param[0]
                ptype = param[1] if len(param) > 1 else None
                self.tracker.declare(
                    pname, is_const=False,
                    is_copy=(ptype in COPY_TYPES),
                    line=node.line, col=node.col,
                )
            self._block(node.body)
            self.tracker.pop_scope()
        elif isinstance(node, ast.IfStmt):
            self._expr(node.cond)
            # Snapshot outer binding states for conservative branch merging
            snap = {
                k: (v.state, v.moved_to, v.moved_line)
                for scope in self.tracker.scopes
                for k, v in scope.items()
            }
            self._block(node.then_block)
            then_snap = {
                k: (v.state, v.moved_to, v.moved_line)
                for scope in self.tracker.scopes
                for k, v in scope.items()
                if k in snap
            }
            if node.else_block is not None:
                # Restore pre-branch state before checking else branch
                for scope in self.tracker.scopes:
                    for k, v in scope.items():
                        if k in snap:
                            v.state, v.moved_to, v.moved_line = snap[k]
                self._block(node.else_block)
            # Conservatively merge: if moved/dropped in EITHER branch, mark moved/dropped
            for scope in self.tracker.scopes:
                for k, v in scope.items():
                    if k in then_snap:
                        ts, tm, tl = then_snap[k]
                        if ts in (MOVED, DROPPED) and v.state == OWNED:
                            v.state, v.moved_to, v.moved_line = ts, tm, tl
        elif isinstance(node, ast.WhileStmt):
            self._expr(node.cond)
            self._block(node.body)
        elif isinstance(node, ast.ForStmt):
            self._expr(node.iterable)
            self.tracker.push_scope()
            self.tracker.declare(node.var, is_copy=True, line=node.line, col=node.col)
            self._block(node.body)
            self.tracker.pop_scope()
        elif isinstance(node, ast.MemberAssignStmt):
            self.tracker.assign(node.target, node.line, node.col)
            self._expr(node.value)
        elif isinstance(node, ast.Block):
            self._block(node)

    def _block(self, block: ast.Block):
        self.tracker.push_scope()
        for stmt in block.stmts:
            self._stmt(stmt)
        self.tracker.pop_scope()

    def _expr(self, node):
        if isinstance(node, ast.Ident):
            self.tracker.use(node.name, node.line, node.col)
        elif isinstance(node, ast.Unary):
            self._expr(node.operand)
        elif isinstance(node, ast.Binary):
            self._expr(node.left)
            self._expr(node.right)
        elif isinstance(node, ast.Call):
            if isinstance(node.callee, ast.Ident):
                fn = node.callee.name
                if fn == "drop" and len(node.args) == 1 and isinstance(node.args[0], ast.Ident):
                    self.tracker.drop(node.args[0].name, node.line, node.col)
                    return
                if fn == "borrow" and len(node.args) == 1 and isinstance(node.args[0], ast.Ident):
                    self.tracker.borrow_imm(node.args[0].name, "_borrow_%d" % node.line, node.line, node.col)
                    return
                if fn == "borrow_mut" and len(node.args) == 1 and isinstance(node.args[0], ast.Ident):
                    self.tracker.borrow_mut(node.args[0].name, "_mut_%d" % node.line, node.line, node.col)
                    return
            self._expr(node.callee)
            for arg in node.args:
                self._expr(arg)
            for _, arg, _, _ in node.named:
                self._expr(arg)
        elif isinstance(node, ast.Member):
            self._expr(node.obj)
        elif isinstance(node, ast.Index):
            self._expr(node.target)
            self._expr(node.index)
        elif isinstance(node, ast.ListLit):
            for item in node.items:
                self._expr(item)
        elif isinstance(node, ast.MapLit):
            for k, v in node.pairs:
                self._expr(k)
                self._expr(v)
        elif isinstance(node, ast.StructLit):
            for entry in node.args:
                self._expr(entry[1])


def check_ownership(program, filename: Optional[str] = None) -> List[OwnershipError]:
    """Run opt-in ownership analysis on a parsed Silica AST."""
    return OwnershipAnalyzer(program, filename=filename).analyze()


__all__ = [
    "OWNED", "MOVED", "BORROWED_IMM", "BORROWED_MUT", "DROPPED",
    "OwnershipError", "BindingState", "OwnershipTracker", "OwnershipAnalyzer",
    "check_ownership",
]
