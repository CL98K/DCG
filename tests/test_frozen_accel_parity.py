"""Frozen Table arrays retain runtime parity without accelerator dispatch."""

from dcg import runtime as rt
from dcg.value_shapes import _FrozenList


class _AccelSpy:
    def __init__(self):
        self.calls = []

    def cl(self, value):
        self.calls.append(("cl", value))
        return None

    def __getattr__(self, name):
        self.calls.append((name,))
        raise AssertionError("unexpected accelerator access: %s" % name)


def test_clone_frozen_list_skips_accelerator_and_returns_mutable_deep_copy(monkeypatch):
    frozen = _FrozenList([1, _FrozenList([2, {"x": 3}])])
    spy = _AccelSpy()
    monkeypatch.setattr(rt, "_ACC", spy)
    monkeypatch.setattr(rt, "_HAS_CL", True)

    clone = rt._cl(frozen)

    assert spy.calls == []
    assert type(clone) is list
    assert type(clone[1]) is list
    assert clone == [1, [2, {"x": 3}]]
    clone[1][1]["x"] = 9
    assert frozen[1][1]["x"] == 3


def test_append_and_index_helpers_keep_frozen_array_semantics_without_accelerator(monkeypatch):
    frozen = _FrozenList(["a", "b"])
    spy = _AccelSpy()
    monkeypatch.setattr(rt, "_ACC", spy)

    assert rt._ap(frozen, "c") == ["a", "b", "c"]
    assert rt._ix_get(frozen, 1) == "b"
    assert rt._ix_get(frozen, 9) is rt.UNDEF
    assert spy.calls == []
