"""Table snapshots must preserve JSON shapes throughout runtime helpers."""

import pytest

import dcg
from dcg.runtime import (
    _S, _as_list, _av, _cl, _ct, _ds, _ea, _hb, _ix_get, _ja, _jo, _jn, _ky, _lk, _mg,
    _ap, _mn, _mx, _rd, _rv, _sg, _sm, _ty, _zp, UNDEF,
)


def _snapshot():
    table = dcg.Table([{
        "id": 1,
        "values": [1, 2, 3],
        "object": {"x": 7},
        "objects": [{"x": 2}, {"x": 5}],
    }])
    return table.index("id").g(1)


def test_frozen_values_keep_json_shapes_and_common_array_semantics():
    row = _snapshot()
    values, obj = row["values"], row["object"]

    assert _ja(values) and _jo(obj)
    assert _ty(values) == "array"
    assert _ty(obj) == "object"
    assert _ct(values) == 3
    assert _as_list(values) == [1, 2, 3]
    assert _ap(values, [4]) == [1, 2, 3, 4]
    assert _mn(values) == 1
    assert _mx(values) == 3
    assert _av(values) == 2
    assert _rv(values) == [3, 2, 1]
    assert _sg([values[0]]) == 1
    assert _zp(values, ("a", "b", "c")) == [[1, "a"], [2, "b"], [3, "c"]]
    assert _ky(obj) == ["x"]
    assert _lk(obj, "x") == 7
    assert _S(values) == "[1,2,3]"
    assert _S(obj) == '{"x":7}'
    assert _jn(values, ",") == "1,2,3"
    nested = dcg.Table([{"a": [[1, 2], [3]]}]).rows[0]["a"]
    assert _jn(nested, ",") == "1,2,3"
    assert _ix_get(values, "x") is not values
    assert _ix_get(values, "x") is UNDEF
    assert _ix_get(obj, []) is UNDEF
    assert _hb(values) is values
    assert _hb(obj) is obj


def test_frozen_nested_path_index_and_generated_lookup_work():
    table = dcg.Table([{"profile": {"id": 41}, "value": "nested"}])
    index = table.index("$.profile.id")
    assert index.gv(41, "value") == "nested"

    schema = {
        "name": "frozen_nested_path",
        "input": {"source": "$"},
        "output": {"shape": "rows"},
        "out": {"fields": {
            "value": {"type": "str", "expr": "$lookup($.id, 'r', '$.profile.id', 'value')"},
        }},
    }
    src = dcg.generate(schema)
    ns = {}
    exec(compile(src, "<generated-frozen-nested-test>", "exec"), ns)
    bound = dcg.prepare(dcg.specs_of(schema), {"r": table}, release=False)
    assert ns["run"]([{"id": 41}], bound) == [{"value": "nested"}]


def test_frozen_object_and_array_helpers_work_without_mutating_snapshot():
    row = _snapshot()
    assert _sm(row["values"]) == 6
    assert _mg(row["objects"]) == {"x": 5}
    assert _ea(row["object"], lambda value, key: (key, value)) == [("x", 7)]
    assert _rd(row["values"], lambda acc, value: acc + value, 0) == 6
    clone = _cl(row["object"])
    assert clone == {"x": 7} and type(clone) is dict
    long_values = dcg.Table([{"a": list(range(40))}]).rows[0]["a"]
    clone = _cl(long_values)
    assert clone == list(range(40)) and type(clone) is list
    assert _ds([row["values"], [1, 2, 3]]) == [[1, 2, 3]]
    assert row["values"] == [1, 2, 3]
    assert row["object"]["x"] == 7


def test_frozen_object_sum_keeps_type_error_and_custom_sequence_is_not_array():
    row = _snapshot()
    with pytest.raises(TypeError, match=r"\$sum: 元素必须是数值"):
        _sm(row["object"])

    class CustomSequence:
        def __iter__(self):
            return iter((1, 2))

        def __len__(self):
            return 2

    custom = CustomSequence()
    assert not _ja(custom)
    assert _ty(custom) == "object"


def test_generated_program_receives_frozen_table_values_as_json_shapes():
    fields = {
        "kind": {"type": "str", "expr": "$type($lookup($.id, 'r', 'id', 'values'))"},
        "count": {"type": "int64", "expr": "$count($lookup($.id, 'r', 'id', 'values'))"},
        "sum": {"type": "int64", "expr": "$sum($lookup($.id, 'r', 'id', 'values'))"},
        "lookup": {"type": "object", "expr": "$lookup($.id, 'r', 'id', 'object')"},
    }
    schema = {
        "name": "frozen_shapes",
        "input": {"source": "$"},
        "output": {"shape": "rows"},
        "out": {"fields": fields},
    }
    src = dcg.generate(schema)
    ns = {}
    exec(compile(src, "<generated-frozen-shape-test>", "exec"), ns)
    right = dcg.Table([{"id": 1, "values": [1, 2], "object": {"x": 9}}])
    bound = dcg.prepare(dcg.specs_of(schema), {"r": right}, release=False)
    out = ns["run"]([{"id": 1}], bound)
    assert out == [{"kind": "array", "count": 2, "sum": 3, "lookup": {"x": 9}}]
