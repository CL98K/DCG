# -*- coding: utf-8 -*-
"""Schema naming and IR analysis helpers for source generation."""
from __future__ import annotations

import hashlib
import json
import math

from . import ir as _ir
from .schema import SchemaError


def literal_kind(value):
    """Return a JSON-like scalar category, keeping bool distinct from numbers."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str"
    if value is None:
        return "null"
    return "other"


def literal_truth(value):
    """Return DCG's literal truth value used for constant short-circuiting."""
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value != ""
    return bool(value)


def cse_key(node):
    """Build a CSE key while ignoring trailing IR source-location tuples."""
    if isinstance(node, list):
        return tuple(cse_key(item) for item in node)
    if not isinstance(node, tuple):
        return node
    items = list(node)
    if len(items) > 1:
        last = items[-1]
        if (isinstance(last, tuple) and len(last) == 2
                and all(isinstance(value, int) for value in last)):
            items.pop()
    return tuple(cse_key(item) for item in items)


def finite_number(value):
    """Whether a value is a finite numeric literal (excluding booleans)."""
    return literal_kind(value) == "num" and math.isfinite(value)


def canonical_json(schema: dict) -> str:
    """Canonical JSON: sorted keys, compact separators, Unicode preserved."""
    return json.dumps(schema, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def schema_sha1(schema: dict) -> str:
    """Hash the canonical schema representation."""
    return hashlib.sha1(canonical_json(schema).encode("utf-8")).hexdigest()


def gen_name(schema: dict) -> str:
    """Artifact module name is the schema's human-readable name."""
    if not isinstance(schema, dict) or not isinstance(schema.get("name"), str):
        raise SchemaError("name", "gen_name() 需要含字符串 name 的 schema")
    return schema["name"]


def _chain(node):
    """Convert a literal index chain into a tuple, or return None."""
    segs: list = []
    cur = node
    while True:
        k = cur[0]
        if k == _ir.ROOT:
            return tuple(reversed(segs))
        if k != _ir.INDEX:
            return None
        idx = cur[2]
        if idx[0] != _ir.LIT or not isinstance(idx[1], (str, int)) \
                or isinstance(idx[1], bool):
            return None
        segs.append(idx[1])
        cur = cur[1]


def _index_const_chain(node):
    """Return a literal-only field path when the IR node is one."""
    return _chain(node)


def _is_const(spec: dict) -> bool:
    """Identify field specifications that provide a constant."""
    return "const" in spec


def _has_free_data_ref(node) -> bool:
    """Detect data references that prevent context-free evaluation."""
    stack = [node]
    while stack:
        n = stack.pop()
        if not isinstance(n, tuple) or not n:
            continue
        k = n[0]
        if k in (_ir.FIELD, _ir.ROOT, _ir.INDEX):
            return True
        if k == _ir.LAMBDA:
            return True
        stack.extend(c for c in n[1:] if isinstance(c, tuple))
    return False


def _mentions_position(node, params) -> bool:
    """Check whether a callback depends on its position argument."""
    if len(params) < 2:
        return _mentions_position_call(node)
    idx = params[1]
    stack = [node]
    while stack:
        n = stack.pop()
        if not isinstance(n, tuple) or not n:
            continue
        if n[0] == _ir.VAR and n[1] == idx:
            return True
        if n[0] == _ir.CALL and n[1] == "$position":
            return True
        stack.extend(c for c in n[1:] if isinstance(c, tuple))
        if n[0] == _ir.LAMBDA:
            return True
    return False


def _mentions_position_call(node) -> bool:
    """Find explicit position calls or nested lambdas in an IR tree."""
    stack = [node]
    while stack:
        n = stack.pop()
        if not isinstance(n, tuple) or not n:
            continue
        if n[0] == _ir.CALL and n[1] == "$position":
            return True
        if n[0] == _ir.LAMBDA:
            return True
        stack.extend(c for c in n[1:] if isinstance(c, tuple))
    return False


_BOOL_BIN_OPS = frozenset({"<", "<=", ">", ">=", "=", "!=", "in"})
_BOOL_FUNCS = frozenset({"$exists", "$boolean", "$contains"})


def _bool_valued(node) -> bool:
    """Recognize IR forms whose result is guaranteed to be boolean."""
    if not isinstance(node, tuple) or not node:
        return False
    k = node[0]
    if k == _ir.BIN:
        op = node[1]
        if op in _BOOL_BIN_OPS:
            return True
        return op in ("and", "or")
    if k == _ir.UNARY:
        return node[1] == "not"
    if k == _ir.CALL:
        return node[1] in _BOOL_FUNCS
    if k == _ir.COND:
        return _bool_valued(node[2]) and _bool_valued(node[3])
    return False


def _func_kind() -> str:
    """Provide the shared kind label for callable expressions."""
    return "func"


def _cycle_hint(deps: dict, names) -> str:
    """Format one deterministic dependency cycle for validation errors."""
    subset = set(names)

    def dfs(n, stack):
        """Follow dependencies until a name repeats or the branch ends."""
        if n in stack:
            i = stack.index(n)
            return " -> ".join(stack[i:] + [n])
        for d in sorted(deps.get(n, ())):
            if d in subset:
                r = dfs(d, stack + [n])
                if r:
                    return r
        return ""

    for n in names:
        r = dfs(n, [])
        if r:
            return r
    return " -> ".join(names)


def stable_topo(deps: dict, names: list, path: str) -> list:
    """Stable dependency ordering, preserving declaration order for ties."""
    order: list = []
    done: set = set()
    remaining = list(names)
    while remaining:
        ready = [name for name in remaining if deps[name] <= done]
        if not ready:
            raise SchemaError(path, "字段依赖成环: " + _cycle_hint(deps, remaining))
        for name in ready:
            order.append(name)
            done.add(name)
        remaining = [name for name in remaining if name not in done]
    return order


def is_pure_ir(node, impure_calls) -> bool:
    """Return whether an IR tree avoids user-code and impure call nodes."""
    if not isinstance(node, tuple) or not node:
        return True
    kind = node[0]
    if kind in (_ir.PY, _ir.PYBLOCK, _ir.RFUNC):
        return False
    if kind == _ir.CALL and node[1] in impure_calls:
        return False
    return all(is_pure_ir(child, impure_calls) for child in _ir.children(node))
