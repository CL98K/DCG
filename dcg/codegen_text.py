# -*- coding: utf-8 -*-
"""Text-level helpers used by the DCG source generator.

This module deliberately depends only on the jx compiler's lexical markers;
``dcg.codegen`` re-exports these names for compatibility with existing callers.
"""
from __future__ import annotations

import re
import math

from .jx import FIELD_REF
from .jx.compiler import PY_SAFE_MODULES, _PY_ROW_PLACEHOLDER

_QUOTED = re.compile(r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")
_BARE_DOLLAR_RE = re.compile(r"\$(?![A-Za-z_0-9$])")


def literal_text(value) -> str:
    """Render one Python literal without emitting unresolved non-finite names."""
    if type(value) is float and not math.isfinite(value):
        if value != value:
            return "float('nan')"
        return "float('inf')" if value > 0 else "float('-inf')"
    return repr(value)


def uses_runtime_helpers(text: str, import_names) -> bool:
    """Whether generated text references any runtime helper import name."""
    return bool(set(re.findall(r"[A-Za-z_]\w*", text)) & set(import_names))


def runtime_local_bindings(text: str, runtime_names) -> list:
    """Return deterministic local bindings for runtime helpers used in text."""
    used = set(re.findall(r"[A-Za-z_]\w*", text)) & set(runtime_names)
    return [" " + name + "=_g[" + repr(name) + "]" for name in sorted(used)]


def _unquoted_parts(text):
    """Return fragments outside string literals."""
    return [p for i, p in enumerate(_QUOTED.split(text)) if i % 2 == 0]


def _safe_modules_used(text):
    """Find ``PY_SAFE_MODULES`` names referenced outside string literals."""
    found = set()
    for part in _unquoted_parts(text):
        for mod in PY_SAFE_MODULES:
            if re.search(r"(?<![\w.])%s\s*\." % re.escape(mod), part):
                found.add(mod)
    return sorted(found)


def _sub_name(text: str, name: str, repl: str) -> str:
    """Replace a bare name while preserving string literal contents."""
    pat = re.compile(r"(?<![\w.])%s(?![\w])" % re.escape(name))
    parts = _QUOTED.split(text)
    return "".join(p if i % 2 else pat.sub(repl, p) for i, p in enumerate(parts))


def _pyblock_stmts_use_dollar(stmts: str) -> bool:
    """Whether a py-block body contains a bare ``$`` reference."""
    body = []
    i = 0
    n = len(stmts)
    while i < n:
        c = stmts[i]
        if c == "\\" and i + 1 < n and stmts[i + 1] == "`":
            body.append("`")
            i += 2
            continue
        if c == "`":
            end = stmts.find("`", i + 1)
            while end > 0 and stmts[end - 1] == "\\":
                end = stmts.find("`", end + 1)
            if end < 0:
                body.append(stmts[i + 1:])
                break
            body.append(stmts[i + 1:end])
            i = end + 1
            continue
        body.append(c)
        i += 1
    text = "".join(body)
    text = FIELD_REF.sub("", text)
    text = text.replace(_PY_ROW_PLACEHOLDER, "")
    return _BARE_DOLLAR_RE.search(text) is not None


def _mask_backticks_for_parse(text: str) -> str:
    """Replace backtick segments with identifiers for ``ast.parse``."""
    out = []
    seen = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] == "`":
            out.append("`")
            i += 2
            continue
        if c == "`":
            end = text.find("`", i + 1)
            while end > 0 and text[end - 1] == "\\":
                end = text.find("`", end + 1)
            if end < 0:
                out.append(text[i:])
                break
            out.append("__jxbt%d" % seen)
            seen += 1
            i = end + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)
