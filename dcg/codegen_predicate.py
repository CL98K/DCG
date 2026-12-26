# -*- coding: utf-8 -*-
"""Pure helpers for recognizing lookup predicates and range shapes."""
from __future__ import annotations

import re

from . import ir as _ir

PRED_VAR = re.compile(r"\$(l|r)\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")


def pred_flatten(text, side):
    """Fold `$.a.b` into `$<side>.a.b`, leaving string literals untouched."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        if text.startswith("$.", i) or (c == "$" and i + 1 == n):
            out.append("$" + side)
        else:
            out.append(c)
        i += 1
    return "".join(out)


def pred_rewrite(text):
    """Rewrite `$l.x` / `$r.x` into JX variables; return text and side/path map."""
    text = pred_flatten(text, "l")
    info = {}

    def sub(match):
        """Assign a stable variable name to one predicate path match."""
        base, path = match.group(1), match.group(2)
        name = "%s%d" % (base, len(info))
        info[name] = (base, path)
        return "$" + name

    return PRED_VAR.sub(sub, text), info


def pred_map(info, data_var):
    """Map predicate variables to emitted Python access expressions."""
    out = {}
    for name, (base, path) in info.items():
        prefix = "_r" if base == "r" else data_var
        out[name] = prefix + "".join("[%r]" % p for p in path.split("."))
    return out


def ppath(node, info):
    """Return `(side, path)` for a pure `$l.x` / `$.x` / `$r.x` path."""
    segs = []
    cur = node
    while isinstance(cur, tuple) and cur and cur[0] == _ir.INDEX:
        name = cur[2]
        if not (isinstance(name, tuple) and name and name[0] == "name"):
            return None
        segs.append(name[1])
        cur = cur[1]
    if not (isinstance(cur, tuple) and cur and cur[0] == _ir.VAR):
        return None
    base = cur[1]
    if base in info:
        if segs:
            return None
        return info[base]
    if base not in ("$l", "$r", "$") or not segs:
        return None
    segs.reverse()
    return ("r" if base == "$r" else "l", ".".join(segs))


def null_eq_path(node, info):
    """Return right-row path from `$r.x = null`, either side first."""
    if not (isinstance(node, tuple) and node[0] == _ir.BIN and node[1] == "="):
        return None
    a, b = node[2], node[3]
    pa = ppath(a, info)
    if pa and pa[0] == "r" and b[0] == _ir.LIT and b[1] is None:
        return pa[1]
    pb = ppath(b, info)
    if pb and pb[0] == "r" and a[0] == _ir.LIT and a[1] is None:
        return pb[1]
    return None


def hi_of(node, info):
    """Return upper-bound path for `x < $r.hi` or `$r.hi > x`."""
    if not (isinstance(node, tuple) and node[0] == _ir.BIN):
        return None
    op = node[1]
    pa, pb = ppath(node[2], info), ppath(node[3], info)
    if pa is None or pb is None:
        return None
    if op == "<" and pa[0] == "l" and pb[0] == "r":
        return pb[1]
    if op == ">" and pa[0] == "r" and pb[0] == "l":
        return pa[1]
    return None


def cmp_hi(node, info):
    """Extract an upper-bound path, including null-guarded predicates."""
    if not (isinstance(node, tuple) and node[0] == _ir.BIN):
        return None
    if node[1] == "or":
        for a, b in ((node[2], node[3]), (node[3], node[2])):
            name = null_eq_path(a, info)
            if name is not None:
                return name if hi_of(b, info) == name else None
        return None
    return hi_of(node, info)


def cmp_lo(node, info):
    """Return `(left-row value node, right-row lower-bound path)`."""
    if not (isinstance(node, tuple) and node[0] == _ir.BIN):
        return None
    op = node[1]
    a, b = node[2], node[3]
    pa, pb = ppath(a, info), ppath(b, info)
    if pa is None or pb is None:
        return None
    if op == "<=" and pa[0] == "r" and pb[0] == "l":
        return (b, pa[1])
    if op == ">=" and pa[0] == "l" and pb[0] == "r":
        return (a, pb[1])
    return None


def range_pat(node, info):
    """Recognize `$r.lo <= x and x < $r.hi` range-index predicate."""
    if not (isinstance(node, tuple) and node[0] == _ir.BIN and node[1] == "and"):
        return None
    lo = cmp_lo(node[2], info)
    if lo is None:
        lo = cmp_lo(node[3], info)
        if lo is None:
            return None
        hi = cmp_hi(node[2], info)
    else:
        hi = cmp_hi(node[3], info)
    if hi is None:
        return None
    return (lo[0], lo[1], hi)
