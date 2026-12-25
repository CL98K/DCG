"""索引缓存键回归：hash / range 两种索引在 ``Table._indexes`` 里不得互相顶掉。

缺陷形态：``Table.index()`` 的键尾是 ``None``，``Table.range()`` 在 ``hi is None``
时键尾也是 ``None``，两者完全相同，于是先建的那种索引会被当成另一种返回。
本文件钉住「同一 ``key`` 上 hash 与 range 并存各自正确」，以及 ``find()`` 按
``kind`` 取索引。
"""

import pytest

from dcg.table import Index, RangeIndex, Table, bind, prepare


# 同一 ``key``（``id``）上同时能建 hash 与 range：range 的上界用真实列名 ``ih``。
ROWS = [
    {"id": 1, "ih": 10, "rate": 0.05},
    {"id": 2, "ih": 20, "rate": 0.08},
    {"id": 3, "ih": None, "rate": 0.11},
]

# CSV 形状（列标题 + 数组行）走 ``Index`` / ``RangeIndex`` 的 dict 版子类。
ROWS_CSV = [
    ["id", "ih", "rate"],
    [[1, 10, 0.05], [2, 20, 0.08], [3, None, 0.11]],
]


def _ladder():
    return Table([
        {"lo": 0, "hi": 100, "rate": 0.05},
        {"lo": 100, "hi": None, "rate": 0.08},
    ])


# --------------------------------------------------------------------------
# 1) hash 先建，再在同一 key 上建 range（上界是真实列名）
# --------------------------------------------------------------------------
def test_index_then_range_on_the_same_key_keeps_both_indexes():
    t = Table(ROWS)
    h = t.index("id")
    r = t.range("id", "ih")

    assert isinstance(h, Index) and not isinstance(h, RangeIndex)
    assert isinstance(r, RangeIndex)
    assert r is not h
    assert h.spec()[0] == "hash"
    assert r.spec()[0] == "range"
    assert h.spec() == ("hash", "id", "strict", "one", None)
    assert r.spec() == ("range", "id", "strict", "one", "ih")
    # 两个索引真的各自留在缓存里，谁也没覆盖谁
    assert len(t._indexes) == 2
    # 各自按自己的语义工作：hash 按值取行，range 按 lo <= x < hi 取行
    assert h.gv(2, "rate") == 0.08
    assert r.pv(2, "rate") == 0.08
    assert r.pv(3, "rate") == 0.11


# --------------------------------------------------------------------------
# 2) range 先建，再在同一 key 上建 hash
# --------------------------------------------------------------------------
def test_range_then_index_on_the_same_key_keeps_both_indexes():
    t = Table(ROWS)
    r = t.range("id", "ih")
    h = t.index("id")

    assert isinstance(r, RangeIndex)
    assert isinstance(h, Index) and not isinstance(h, RangeIndex)
    assert h is not r
    assert len(t._indexes) == 2
    assert r.pv(1, "rate") == 0.05
    assert h.gv(1, "rate") == 0.05
    # 同一规格再取一次仍是同一个对象（幂等）
    assert t.range("id", "ih") is r
    assert t.index("id") is h
    assert len(t._indexes) == 2


# --------------------------------------------------------------------------
# 3) 两者并存后 find() 按 kind 拿对的类型
# --------------------------------------------------------------------------
def test_find_returns_the_index_of_the_requested_kind():
    t = Table(ROWS)
    h = t.index("id")
    r = t.range("id", "ih")

    assert t.find("hash", "id", "strict", "one", None) is h
    assert t.find("range", "id", "strict", "one", "ih") is r
    assert isinstance(t.find("hash", "id", "strict", "one", None), Index)
    assert isinstance(t.find("range", "id", "strict", "one", "ih"), RangeIndex)
    # hash 的 mode / strategy 有运行期语义，不能兜底
    assert t.find("hash", "id", "strict", "first", None) is None
    # range 的 mode / strategy 只用于规格匹配，按 (key, hi) 兜底仍要认出来
    assert t.find("range", "id", "loose", "all", "ih") is r


def test_find_hash_never_returns_a_range_index():
    t = Table(ROWS)
    r = t.range("id", "ih")

    # 哈希规格带 hi 不只是「没有这个索引」，更不得把同 key 的 range 索引交出来
    assert t.find("hash", "id", "strict", "one", "ih") is None
    assert t.find("hash", "id", "strict", "one", None) is None
    assert t.find("range", "id", "strict", "one", "ih") is r


# --------------------------------------------------------------------------
# 4) hi 为 None 时不得命中哈希索引
# --------------------------------------------------------------------------
def test_range_with_hi_none_does_not_return_the_hash_index():
    t = Table(ROWS)
    h = t.index("id")

    # 找 range 索引时绝不能把哈希索引交出来
    assert t.find("range", "id", "strict", "one", None) is None
    # ``hi`` 是上界列名，None 不是合法列名：必须显式报错，不能静默返回别的索引
    with pytest.raises(ValueError, match="上界列名"):
        t.range("id", None)
    # 报错不得污染缓存（也不得把哈希索引挤掉）
    assert len(t._indexes) == 1
    assert t.find("hash", "id", "strict", "one", None) is h


# --------------------------------------------------------------------------
# 5) hi 非 None 的 range 与同 key 的 hash 并存（上界开放那一行照常按 +inf）
# --------------------------------------------------------------------------
def test_open_upper_bound_row_still_means_plus_inf():
    t = Table(ROWS)
    r = t.range("id", "ih")          # 第 3 行 ih 为 None → 上界 +inf
    t.index("id")

    assert r.pv(3, "rate") == 0.11
    assert r.pr(1000)["rate"] == 0.11
    assert r.pick(1000)["rate"] == 0.11


# --------------------------------------------------------------------------
# 6) prepare() 同时含 hash 与 range 规格 → 两个不同索引
# --------------------------------------------------------------------------
def test_prepare_builds_hash_and_range_indexes_for_the_same_key():
    t = Table(ROWS)
    specs = [
        {"table": "r", "key": "id", "kind": "hash", "mode": "strict", "strategy": "one"},
        {"table": "r", "key": "id", "kind": "range", "hi": "ih", "mode": "strict", "strategy": "one"},
    ]
    bound = prepare(specs, {"r": t}, release=False)

    assert isinstance(bound["r"].s0, Index) and not isinstance(bound["r"].s0, RangeIndex)
    assert isinstance(bound["r"].s1, RangeIndex)
    assert bound["r"].s0 is not bound["r"].s1
    assert bound["r"].s0.spec() == ("hash", "id", "strict", "one", None)
    assert bound["r"].s1.spec() == ("range", "id", "strict", "one", "ih")
    assert bound["r"].s0.gv(2, "rate") == 0.08
    assert bound["r"].s1.pv(3, "rate") == 0.11


def test_prepare_range_spec_without_hi_raises_clearly():
    t = Table(ROWS)
    with pytest.raises(ValueError, match="上界列名"):
        prepare([{"table": "r", "key": "id", "kind": "range"}], {"r": t},
                release=False)


# --------------------------------------------------------------------------
# 7) bind() 仍认得手工建的同 (key, hi) 区间索引（mode / strategy 不参与）
# --------------------------------------------------------------------------
def test_bind_still_matches_a_hand_built_range_index():
    t = _ladder()
    hand = t.range(key="lo", hi="hi")
    bound = bind([{"table": "ladder", "key": "lo", "kind": "range", "hi": "hi",
                   "mode": "strict", "strategy": "first"}], {"ladder": t})

    assert bound["ladder"].s0 is hand
    assert bound["ladder"].s0.pv(30, "rate") == 0.05
    assert bound["ladder"].s0.pv(120, "rate") == 0.08


# --------------------------------------------------------------------------
# 8) CSV 形状（列标题 + 数组行）同样是两套索引并存
# --------------------------------------------------------------------------
def test_csv_shape_keeps_hash_and_range_indexes_apart():
    t = Table(ROWS_CSV)
    h = t.index("id")
    r = t.range("id", "ih")

    assert type(h).__name__ == "Index"
    assert type(r).__name__ == "RangeIndex"
    assert h.spec() == ("hash", "id", "strict", "one", None)
    assert r.spec() == ("range", "id", "strict", "one", "ih")
    assert len(t._indexes) == 2
    assert h.gv(2, "rate") == 0.08
    assert r.pv(2, "rate") == 0.08
    assert t.find("range", "id", "strict", "one", "ih") is r
    assert t.find("hash", "id", "strict", "one", None) is h


def test_prepare_bind_slots_are_isolated_per_schema_binding():
    t = Table([
        {"id": 1, "rate": "first"},
        {"id": 2, "rate": "second"},
    ])
    first_specs = [{"table": "r", "key": "id"}]
    second_specs = [{"table": "r", "key": "rate", "mode": "loose"}]

    first = prepare(first_specs, {"r": t}, release=False)
    second = prepare(second_specs, {"r": t}, release=False)

    # A second schema using the same Table must not change first's s0 slot.
    assert isinstance(first["r"], Table)
    assert first["r"].s0 is t.index("id")
    assert second["r"].s0 is t.index("rate", mode="loose")
    assert first["r"].s0.g(2)["rate"] == "second"
    assert second["r"].s0.g("first")["id"] == 1

    # bind() must likewise keep its slots distinct from prior prepare/bind calls.
    third_specs = [{"table": "r", "key": "id", "strategy": "first"}]
    t.index("id", strategy="first")
    third = bind(third_specs, {"r": t})
    assert first["r"].s0 is t.index("id")
    assert third["r"].s0 is t.index("id", strategy="first")


def test_prepare_never_writes_slots_to_shared_table():
    t = Table([{"id": 1}, {"id": 2}])
    prepared = prepare(
        [{"table": "r", "key": "id"}], {"r": t}, release=False)

    assert prepared["r"].s0 is t.index("id")
    # The isolated binding is usable without mutating the compatibility slots
    # on the shared Table instance.
    assert not hasattr(t, "s0")
