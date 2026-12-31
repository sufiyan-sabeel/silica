"""Silica X standalone Language Server Protocol (LSP) implementation.

Zero-dependency JSON-RPC 2.0 over stdio supporting:
  * initialize / initialized / shutdown / exit
  * textDocument/didOpen, didChange, didClose
  * Real Silica compiler diagnostics (`textDocument/publishDiagnostics`)
  * textDocument/documentSymbol (sfn, struct, class, let, const)
  * textDocument/completion (keywords, builtin types, document symbols)
  * textDocument/hover

Preserves `silica ide` untouched.
"""

import json
import sys
from typing import Any, Dict, List, Optional

from . import ast
from .engine import check_source
from .errors import SilicaError
from .tokens import BUILTIN_TYPES, KEYWORDS
from .types_x import EXTENDED_KINDS

# LSP SymbolKind constants
_SYM_CLASS = 5
_SYM_FUNCTION = 12
_SYM_VARIABLE = 13
_SYM_CONSTANT = 14
_SYM_STRUCT = 23

# LSP DiagnosticSeverity
_SEV_ERROR = 1

# LSP CompletionItemKind
_COMP_KEYWORD = 14
_COMP_CLASS = 7
_COMP_FUNCTION = 3
_COMP_VARIABLE = 6

_KEYWORD_DOCS: Dict[str, str] = {
    "sfn": "Declare a Silica function: `sfn name(param: Type) -> RetType { ... }`",
    "let": "Declare a mutable binding: `let x: Type = value`",
    "const": "Declare an immutable binding: `const X: Type = value`",
    "si": "Conditional branch (`if`): `si cond { ... }`",
    "sino": "Alternate branch (`else`): `sino { ... }`",
    "tant": "While loop: `tant cond { ... }`",
    "per": "For-each loop: `per item in iterable { ... }`",
    "ret": "Return a value from a function",
    "sprint": "Print a value followed by a newline",
    "dit": "Print a value without a trailing newline",
    "oui": "Boolean true literal",
    "nein": "Boolean false literal",
    "und": "Short-circuit logical AND",
    "ou": "Short-circuit logical OR",
    "non": "Logical NOT",
    "struct": "Declare a named value record with structural equality",
    "class": "Declare an object type with fields, methods, and identity equality",
    "use": "Import a standard library module",
    "halt": "Terminate the program immediately",
    "break": "Exit the innermost loop",
    "continue": "Advance to the next iteration of the innermost loop",
}


class SilicaLSPServer:
    """Pure-Python JSON-RPC 2.0 LSP server backed by the real Silica compiler."""

    def __init__(self, stdin=None, stdout=None):
        self.stdin = stdin or sys.stdin.buffer
        self.stdout = stdout or sys.stdout.buffer
        self.documents: Dict[str, str] = {}
        self.shutdown_requested = False

    def handle_message(self, msg: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Process a single JSON-RPC message and return outbound messages."""
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}
        out: List[Dict[str, Any]] = []

        if method == "initialize":
            out.append(self._response(msg_id, {
                "capabilities": {
                    "textDocumentSync": 1,  # Full document sync
                    "documentSymbolProvider": True,
                    "completionProvider": {"triggerCharacters": [".", ":"]},
                    "hoverProvider": True,
                },
                "serverInfo": {"name": "silica-lsp", "version": "0.11.0-x"},
            }))
        elif method == "initialized":
            pass
        elif method == "shutdown":
            self.shutdown_requested = True
            out.append(self._response(msg_id, None))
        elif method == "exit":
            pass
        elif method == "textDocument/didOpen":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri", "")
            text = doc.get("text", "")
            self.documents[uri] = text
            out.append(self._publish_diagnostics(uri, text))
        elif method == "textDocument/didChange":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri", "")
            changes = params.get("contentChanges") or []
            if changes:
                text = changes[-1].get("text", "")
                self.documents[uri] = text
                out.append(self._publish_diagnostics(uri, text))
        elif method == "textDocument/didClose":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri", "")
            self.documents.pop(uri, None)
            out.append({
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": []},
            })
        elif method == "textDocument/documentSymbol":
            uri = (params.get("textDocument") or {}).get("uri", "")
            text = self.documents.get(uri, "")
            out.append(self._response(msg_id, self._document_symbols(uri, text)))
        elif method == "textDocument/completion":
            uri = (params.get("textDocument") or {}).get("uri", "")
            text = self.documents.get(uri, "")
            out.append(self._response(msg_id, self._completions(text)))
        elif method == "textDocument/hover":
            uri = (params.get("textDocument") or {}).get("uri", "")
            pos = params.get("position") or {}
            text = self.documents.get(uri, "")
            out.append(self._response(msg_id, self._hover(text, pos.get("line", 0), pos.get("character", 0))))
        elif msg_id is not None:
            out.append({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": "Method not found: %s" % method},
            })
        return out

    def _response(self, msg_id, result):
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _publish_diagnostics(self, uri: str, text: str) -> Dict[str, Any]:
        diags: List[Dict[str, Any]] = []
        try:
            check_source(text, filename=uri)
        except SilicaError as err:
            line = max(0, (err.line or 1) - 1)
            col = max(0, (err.col or 1) - 1)
            message = err.message
            if err.hint:
                message += " (hint: %s)" % err.hint
            diags.append({
                "range": {
                    "start": {"line": line, "character": col},
                    "end": {"line": line, "character": col + 1},
                },
                "severity": _SEV_ERROR,
                "source": "silica",
                "message": message,
            })
        return {
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": uri, "diagnostics": diags},
        }

    def _document_symbols(self, uri: str, text: str) -> List[Dict[str, Any]]:
        symbols: List[Dict[str, Any]] = []
        try:
            program, _comments, _checker = check_source(text, filename=uri, require_main=False)
        except SilicaError:
            try:
                from .lexer import tokenize
                from .parser import parse
                tokens, _ = tokenize(text, uri)
                program = parse(tokens, uri)
            except SilicaError:
                return symbols
        for stmt in getattr(program, "stmts", ()):
            line = max(0, (getattr(stmt, "line", 1) or 1) - 1)
            col = max(0, (getattr(stmt, "col", 1) or 1) - 1)
            rng = {
                "start": {"line": line, "character": col},
                "end": {"line": line, "character": col + len(getattr(stmt, "name", ""))},
            }
            if isinstance(stmt, ast.FuncDecl):
                symbols.append({"name": stmt.name, "kind": _SYM_FUNCTION, "range": rng, "selectionRange": rng})
            elif isinstance(stmt, ast.StructDecl):
                symbols.append({"name": stmt.name, "kind": _SYM_STRUCT, "range": rng, "selectionRange": rng})
            elif isinstance(stmt, ast.ClassDecl):
                symbols.append({"name": stmt.name, "kind": _SYM_CLASS, "range": rng, "selectionRange": rng})
            elif isinstance(stmt, ast.LetStmt):
                kind = _SYM_CONSTANT if stmt.is_const else _SYM_VARIABLE
                symbols.append({"name": stmt.name, "kind": kind, "range": rng, "selectionRange": rng})
        return symbols

    def _completions(self, text: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for kw in sorted(KEYWORDS):
            items.append({"label": kw, "kind": _COMP_KEYWORD, "detail": _KEYWORD_DOCS.get(kw, "Silica keyword")})
        for tname in sorted(set(BUILTIN_TYPES) | set(EXTENDED_KINDS)):
            items.append({"label": tname, "kind": _COMP_CLASS, "detail": "Silica type"})
        for sym in self._document_symbols("<buf>", text):
            ckind = _COMP_FUNCTION if sym["kind"] == _SYM_FUNCTION else _COMP_VARIABLE
            items.append({"label": sym["name"], "kind": ckind, "detail": "document symbol"})
        return items

    def _hover(self, text: str, line: int, character: int) -> Optional[Dict[str, Any]]:
        lines = text.splitlines()
        if line < 0 or line >= len(lines):
            return None
        row = lines[line]
        if not row:
            return None
        idx = min(max(0, character), len(row) - 1)
        start = idx
        while start > 0 and (row[start - 1].isalnum() or row[start - 1] == "_"):
            start -= 1
        end = idx
        while end < len(row) and (row[end].isalnum() or row[end] == "_"):
            end += 1
        word = row[start:end]
        if not word:
            return None
        if word in _KEYWORD_DOCS:
            return {"contents": {"kind": "markdown", "value": "**%s** — %s" % (word, _KEYWORD_DOCS[word])}}
        if word in BUILTIN_TYPES or word in EXTENDED_KINDS:
            return {"contents": {"kind": "markdown", "value": "**%s** — Silica built-in type / constraint" % word}}
        for sym in self._document_symbols("<buf>", text):
            if sym["name"] == word:
                return {"contents": {"kind": "markdown", "value": "**%s** — declared in this file" % word}}
        return None

    def serve_forever(self):
        """Read Content-Length framed JSON-RPC messages from stdin until exit."""
        while True:
            headers: Dict[str, str] = {}
            while True:
                raw = self.stdin.readline()
                if not raw:
                    return 0
                line = raw.decode("ascii", errors="replace").strip()
                if not line:
                    break
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length", "0"))
            if length <= 0:
                continue
            body = self.stdin.read(length)
            if not body:
                return 0
            msg = json.loads(body.decode("utf-8"))
            responses = self.handle_message(msg)
            for resp in responses:
                payload = json.dumps(resp).encode("utf-8")
                self.stdout.write(("Content-Length: %d\r\n\r\n" % len(payload)).encode("ascii"))
                self.stdout.write(payload)
                self.stdout.flush()
            if msg.get("method") == "exit":
                return 0 if self.shutdown_requested else 1


__all__ = ["SilicaLSPServer"]
