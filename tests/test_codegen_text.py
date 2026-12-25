# -*- coding: utf-8 -*-
"""Stateless text-emission helpers used by the code generator."""
import math

from dcg.codegen_text import (
    literal_text,
    runtime_local_bindings,
    uses_runtime_helpers,
)


def test_literal_text_preserves_regular_python_repr():
    values = [None, True, 0, -3, 1.25, "quote' and slash\\", [1, "x"], {"k": 2}]
    for value in values:
        assert literal_text(value) == repr(value)


def test_literal_text_emits_resolvable_nonfinite_float_expressions():
    assert literal_text(float("inf")) == "float('inf')"
    assert literal_text(float("-inf")) == "float('-inf')"
    assert literal_text(float("nan")) == "float('nan')"
    for value in (float("inf"), float("-inf"), float("nan")):
        rendered = eval(literal_text(value), {"__builtins__": {"float": float}})
        assert math.isnan(rendered) if math.isnan(value) else rendered == value


def test_runtime_helper_detection_uses_exact_identifier_tokens():
    assert uses_runtime_helpers("_num(x) + other", {"_num"})
    assert not uses_runtime_helpers("_number(x) + my_num", {"_num"})
    # Preserve the former regex behavior: identifier-looking text in literals counts.
    assert uses_runtime_helpers("'_num'", {"_num"})


def test_runtime_local_bindings_are_sorted_and_unique():
    assert runtime_local_bindings("_z(_a) + _a", {"_z", "_a", "unused"}) == [
        " _a=_g['_a']", " _z=_g['_z']",
    ]
