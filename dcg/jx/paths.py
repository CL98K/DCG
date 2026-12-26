# -*- coding: utf-8 -*-
"""Parse and format field-path chains used throughout the compiler."""
from __future__ import annotations

import re

__all__ = ["parse_path", "parse_chain", "FIELD_REF", "count_symbolic", "chain_text"]

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INDEX = re.compile(r"[0-9]+")
_PART = r"(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+)"
#: This regex finds candidate ``$.`` chains; :func:`parse_path` validates them.
FIELD_REF = re.compile(r"\$\.(" + _PART + r"(?:\." + _PART + r")*)")


def parse_chain(chain):
    """Parse a chain without ``$.`` into string/integer segments, or return ``None``."""
    if not isinstance(chain, str) or not chain:
        return None
    segs = []
    for part in chain.split("."):
        if _INDEX.fullmatch(part):
            segs.append(int(part))
        elif _IDENT.fullmatch(part):
            segs.append(part)
        else:
            return None
    return segs


def parse_path(src):
    """Parse a ``$.``-prefixed path into string/integer segments, or return ``None``."""
    if not isinstance(src, str) or not src.startswith("$."):
        return None
    return parse_chain(src[2:])


def count_symbolic(segs) -> int:
    """Count string-valued segments; integer index segments are not symbolic."""
    return sum(1 for seg in segs if isinstance(seg, str))


def chain_text(segs) -> str:
    """Format segments as a chain without the ``$.`` prefix."""
    return ".".join(str(seg) for seg in segs)
