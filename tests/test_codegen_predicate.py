# -*- coding: utf-8 -*-
"""Pure lookup-predicate recognition helpers."""
from dcg import ir
from dcg import codegen_predicate as predicate


def _path(base, *parts):
    node = ir.var(base)
    for part in parts:
        node = ir.index(node, ir.lit(part) if isinstance(part, int)
                        else ("name", part))
    return node


def test_pred_rewrite_flattens_root_but_preserves_quoted_text():
    text, info = predicate.pred_rewrite('$.amount > $r.limit and "$r.nope" != \'.\'')
    # The old rewrite stage also rewrites `$r.path` inside quoted text; preserve it
    # exactly while extracting, rather than quietly changing generated behavior.
    assert text == '$l0 > $r1 and "$r2" != \'.\''
    assert info == {"l0": ("l", "amount"), "r1": ("r", "limit"),
                    "r2": ("r", "nope")}
    assert predicate.pred_map(info, "R") == {
        "l0": "R['amount']", "r1": "_r['limit']", "r2": "_r['nope']"
    }


def test_ppath_accepts_direct_and_rewritten_paths():
    info = {"l0": ("l", "amount"), "r0": ("r", "limit")}
    assert predicate.ppath(_path("$l", "amount", "value"), info) == (
        "l", "amount.value")
    assert predicate.ppath(_path("$r", "limit"), info) == ("r", "limit")
    assert predicate.ppath(ir.var("l0"), info) == ("l", "amount")
    assert predicate.ppath(ir.var("r0"), info) == ("r", "limit")
    assert predicate.ppath(ir.var("other"), info) is None
    assert predicate.ppath(_path("$l", 0), info) is None


def test_range_pat_and_nullable_upper_bound_are_symmetric():
    info = {}
    x = _path("$l", "amount")
    lo = _path("$r", "lo")
    hi = _path("$r", "hi")
    lower = ir.bin_("<=", lo, x)
    upper = ir.bin_("<", x, hi)
    assert predicate.range_pat(ir.bin_("and", lower, upper), info) == (
        x, "lo", "hi")
    assert predicate.range_pat(ir.bin_("and", upper, lower), info) == (
        x, "lo", "hi")

    no_hi = ir.bin_("or", ir.bin_("=", hi, ir.lit(None)), upper)
    assert predicate.range_pat(ir.bin_("and", lower, no_hi), info) == (
        x, "lo", "hi")
    assert predicate.range_pat(ir.bin_("and", lower, ir.bin_("<=", x, hi)), info) is None
