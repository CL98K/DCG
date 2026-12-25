# -*- coding: utf-8 -*-
"""`dcg.Table` 的 CSV 形状输入（`[列标题, 数据行]`）——task-16 的验收测试。

用户诉求（原文）：「lookup 使用的内存表，在构建时是 [dict, dict] 结构？？如果是
这样，必须还需要支持像 csv 这样的结构，单独给出 title 和 list 数据集
[list, list]」。

三条已确认的设计约束由本文件钉住：

1. **原生按位置索引**：索引里只存行对象引用，按列名映射到列下标后取 ``row[i]``。
   任何地方都**不得**把 list 行复制成 dict——复制会让内存翻数倍，与「内存表」的
   诉求相反。本文件用 ``is`` 断言钉住（``test_csv_rows_are_not_copied``）。
2. **不新增公开符号**：没有 ``Table.from_csv``，``dcg.table.__all__`` 不变；只让
   ``Table`` 直接吃这两种形状（``test_no_new_public_symbols``）。
3. **没有 CSV 文件解析 / 分隔符 / I/O**：只有内存里的嵌套 list。

判别是**确定性**的，不猜：见 ``test_shape_*`` 一组用例。
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import dcg                                              # noqa: E402
from dcg.runtime import UNDEF                           # noqa: E402
from dcg.table import Table, prepare, _tm               # noqa: E402

# --------------------------------------------------------------------------- #
# 同一份数据的两种形态：dict 行 / CSV 形状
# --------------------------------------------------------------------------- #
CUSTOMERS_COLS = ["id", "name", "region"]
CUSTOMERS_DATA = [
    [1, "Ada", "N"],
    [2, "Bob", "S"],
]
CUSTOMERS_CSV = [CUSTOMERS_COLS, CUSTOMERS_DATA]
CUSTOMERS_DICT = [
    {"id": 1, "name": "Ada", "region": "N"},
    {"id": 2, "name": "Bob", "region": "S"},
]

ORDERS_DICT = [
    {"id": 10, "cust": 1, "amount": 120},
    {"id": 11, "cust": 2, "amount": 80},
    {"id": 12, "cust": 9, "amount": 30},
]

#: 阶梯表：`hi is None` 表示上界开放
LADDER_CSV = [["lo", "hi", "rate"], [[0, 100, 0.05], [100, None, 0.08]]]
LADDER_DICT = [
    {"lo": 0, "hi": 100, "rate": 0.05},
    {"lo": 100, "hi": None, "rate": 0.08},
]

#: 1:N 场景（同键多行），用来覆盖 `first` / `all`
DUP_COLS = ["id", "v"]
DUP_CSV = [DUP_COLS, [[1, "a"], [1, "b"]]]
DUP_DICT = [{"id": 1, "v": "a"}, {"id": 1, "v": "b"}]


def _csv(rows):
    """把 dict 行按固定列序转成 CSV 形状——只用于**准备测试数据**，不参与实现。"""
    cols = list(rows[0])
    return [cols, [[r[c] for c in cols] for r in rows]]


# --------------------------------------------------------------------------- #
# 1. 形状判别（确定性，不猜）
# --------------------------------------------------------------------------- #

def test_shape_dict_rows_keeps_the_old_path():
    """(a) dict 行列表：`columns` 是 None（旧口径），行对象原样保留。"""
    t = Table(CUSTOMERS_DICT)
    assert t.columns is None
    assert t._pos is None
    assert t.rows is not CUSTOMERS_DICT          # 外层容器是新的
    assert t.rows[0] == CUSTOMERS_DICT[0]         # 行数据快照内容一致
    assert t.rows[0] is not CUSTOMERS_DICT[0]     # dict 行被复制并冻结
    assert t.index(key="id").gv(1, "name") == "Ada"


def test_shape_csv_title_plus_rows():
    """(b) CSV 形状：列标题进 `columns`，数据行进 `rows`，下标表由列名给出。"""
    t = Table([list(CUSTOMERS_COLS), list(CUSTOMERS_DATA)])
    assert t.columns == ("id", "name", "region")
    assert t._pos == {"id": 0, "name": 1, "region": 2}
    assert t.rows == CUSTOMERS_DATA
    assert len(t) == 2


def test_shape_empty_table_is_dict_shaped():
    """空序列没有可判别的元素 → 按 dict 形态处理（0 行），且能正常建索引。"""
    t = Table([])
    assert t.columns is None and t.rows == []
    assert t.index(key="id").g(1) is None
    assert t.range(key="lo", hi="hi").pick(1) is None


def test_shape_ambiguous_rows_raise_with_readable_message():
    """(c) 歧义形态 `[[1,2],[3,4]]`：两种解读都说得通，**不猜**，直接报错。

    报错必须告诉用户怎么写才对（数据行包在第二层并给出列名）。
    """
    with pytest.raises(ValueError) as exc:
        Table([[1, 2], [3, 4]])
    msg = str(exc.value)
    assert "无法判别" in msg
    assert "列标题" in msg
    # 必须给出可照抄的正确写法
    assert '[["a","b"], [[1,2],[3,4]]]' in msg
    assert "dict 行" in msg


def test_shape_title_must_be_all_str():
    """列标题里混进非 str：报错点出第几个、是什么类型。"""
    with pytest.raises(ValueError) as exc:
        Table([["id", 2], [[1, 2]]])
    msg = str(exc.value)
    assert "列标题" in msg and "第 1 个" in msg and "int" in msg


def test_shape_title_must_not_repeat():
    """重复列名：列名是取列的唯一依据，重复就无法确定取哪一列。"""
    with pytest.raises(ValueError, match="列标题重复"):
        Table([["id", "id"], [[1, 2]]])


def test_shape_outer_must_be_exactly_two_elements():
    with pytest.raises(ValueError, match="两元素"):
        Table([["id"], [[1]], [[2]]])


def test_shape_data_rows_must_be_arrays():
    """第二个元素必须是「行的数组」；元素不是数组要报错并给出写法。"""
    with pytest.raises(ValueError) as exc:
        Table([["id", "name"], [1, "Ada"]])
    msg = str(exc.value)
    assert "数据行不是数组" in msg
    assert "第二层" in msg


def test_shape_data_may_be_dict_is_rejected_with_a_pointer():
    with pytest.raises(ValueError, match="dict 行形态"):
        Table([["id"], {"id": 1}])


def test_shape_data_second_element_must_be_an_array_of_rows():
    """第二个元素不是数组（如标量）时报错，且文案要点出**拿到了什么值**。"""
    with pytest.raises(ValueError) as exc:
        Table([["id"], 5])
    msg = str(exc.value)
    assert "第二个元素必须是数据行数组" in msg
    assert "5" in msg and "int" in msg
    # 正确写法必须能照抄
    assert '[["a","b"], [[1,2],[3,4]]]' in msg


def test_shape_row_width_mismatch_raises_not_pads():
    """列数不一致：报错，**不静默补 None**（静默会让 join 结果错得很隐蔽）。"""
    with pytest.raises(ValueError) as exc:
        Table([["id", "name"], [[1]]])
    msg = str(exc.value)
    assert "第 0 个数据行有 1 列" in msg and "2 列不符" in msg
    assert "不静默补" in msg

    with pytest.raises(ValueError, match="第 1 个数据行有 2 列"):
        Table([["id"], [[1], [2, 3]]])


def test_shape_mixed_dict_and_list_rows_raise():
    """首行 dict 但后面混进 list：不是两种合法形态中的任何一种。"""
    with pytest.raises(TypeError, match="行形态不一致"):
        Table([{"a": 1}, [2]])


def test_shape_unknown_first_element_raises():
    with pytest.raises(TypeError, match="无法判别"):
        Table([1, 2])


def test_shape_empty_data_rows_are_ok():
    """`[["id","name"], []]` 合法：有列名、0 行。"""
    t = Table([["id", "name"], []])
    assert t.columns == ("id", "name") and t.rows == []
    assert t.index(key="id").g(1) is None


# --------------------------------------------------------------------------- #
# 2. 行对象同一性（硬要求：没复制）
# --------------------------------------------------------------------------- #

def test_csv_rows_are_not_copied():
    """`t.rows[0] is 传入的那个 list 对象`——证明实现没把 list 行复制成 dict。"""
    raw = [[1]]
    t = Table([["id"], raw])
    assert t.rows[0] == raw[0]
    assert t.rows[0] is not raw[0]
    assert t.columns == ("id",)

    # 多行也是每个行对象原样进来
    t2 = Table([list(CUSTOMERS_COLS), CUSTOMERS_DATA])
    for i, row in enumerate(CUSTOMERS_DATA):
        assert t2.rows[i] == row
        assert t2.rows[i] is not row

    # 外层容器本身是新列表（不改调用方的容器），但元素同一个
    assert t2.rows is not CUSTOMERS_DATA


def test_csv_rows_stay_lists_after_indexing():
    """建索引、取列、聚合之后，表里存的仍然是传入的 list，没被换成 dict。"""
    raw = [[1, "Ada"], [2, "Bob"]]
    t = Table([["id", "name"], raw])
    t.index(key="id").gv(1, "name")
    every = t.index(key="id", strategy="all")
    every.ga(1, "name")
    every.gar(1)
    every.aggs(1, "id", "sum")
    # 索引里存的就是原对象（`a` 返回 `all` 桶里的行列表，其元素是行引用）
    assert every.a(1)[0] == raw[0]
    assert every.a(1)[0] is not raw[0]
    # `one`/`first` 索引的 `g` 直接给行引用本身
    assert t.index(key="id", strategy="first").g(1) == raw[0]
    assert t.index(key="id", strategy="first").g(1) is not raw[0]
    assert type(t.rows[0]).__name__ == "_FrozenList"
    assert t.rows[0] is not raw[0]
    assert type(t.rows[0]) is not dict


def test_csv_table_copies_from_another_table():
    """`Table(table)`：行对象共享、列信息继承。"""
    t = Table([list(CUSTOMERS_COLS), CUSTOMERS_DATA])
    t2 = Table(t, keep_rows=False)
    assert t2.columns == t.columns and t2._pos == t._pos
    assert t2.rows[0] is t.rows[0]
    assert t2.keep_rows is False


# --------------------------------------------------------------------------- #
# 3. 取列入口（5 个 + 聚合）与 dict 行路径逐项相等
# --------------------------------------------------------------------------- #

def test_column_accessors_match_dict_row_table():
    """`gv` / `ga` / `q(col)` / `qa(col)`：CSV 表与同数据 dict 表**逐项相等**。"""
    csv_t = Table([list(CUSTOMERS_COLS), [list(r) for r in CUSTOMERS_DATA]])
    dict_t = Table([dict(r) for r in CUSTOMERS_DICT])

    ci = csv_t.index(key="id")
    di = dict_t.index(key="id")
    assert ci.gv(1, "name") == di.gv(1, "name") == "Ada"
    assert ci.gv(9, "name") == di.gv(9, "name") is None
    # 未知列名：dict 行是 KeyError 后 .get → None；CSV 行也必须是 None
    assert ci.gv(1, "nope") is None and di.gv(1, "nope") is None

    ca = csv_t.index(key="id", strategy="all")
    da = dict_t.index(key="id", strategy="all")
    assert ca.ga(1, "name") == da.ga(1, "name") == ["Ada"]
    assert ca.ga(9, "name") == da.ga(9, "name") == []

    pred = lambda left, row: left["id"] == row["id"]          # noqa: E731
    assert ca.q(1, {"id": 1}, pred, "name") == da.q(1, {"id": 1}, pred, "name")
    assert ca.q(1, {"id": 9}, pred, "name") is None
    assert da.q(1, {"id": 9}, pred, "name") is None
    assert ca.qa(1, {"id": 1}, pred, "region") == \
        da.qa(1, {"id": 1}, pred, "region") == ["N"]
    assert ca.qa(1, {"id": 9}, pred, "region") == da.qa(1, {"id": 9}, pred, "region") == []


def test_column_accessor_skips_none_values():
    """`ga` / `pva` 的旧口径：`None` 值不参与结果列表（两种行形态一致）。"""
    csv_t = Table([["id", "v"], [[1, None], [1, 5]]])
    dict_t = Table([{"id": 1, "v": None}, {"id": 1, "v": 5}])
    assert csv_t.index(key="id", strategy="all").ga(1, "v") == [5]
    assert dict_t.index(key="id", strategy="all").ga(1, "v") == [5]


def test_aggs_on_csv_rows_matches_dict_rows():
    """`aggs`（1:N 聚合）在 CSV 行下取值正确，且与 dict 行表逐项相等。"""
    rows = [[1, 10], [1, 20], [2, 5]]
    csv_t = Table([["g", "v"], rows])
    dict_t = Table([{"g": 1, "v": 10}, {"g": 1, "v": 20}, {"g": 2, "v": 5}])
    ci = csv_t.index(key="g", strategy="all")
    di = dict_t.index(key="g", strategy="all")
    for kind in ("sum", "count", "max", "min", "avg"):
        assert ci.aggs(1, "v", kind) == di.aggs(1, "v", kind), kind
    assert ci.aggs(1, "v", "sum") == 30
    assert ci.aggs(2, "v", "count") == 1
    # 未命中：与 dict 行表口径一致
    assert ci.aggs(9, "v", "sum") == di.aggs(9, "v", "sum")


def test_legacy_full_table_agg_works_on_csv_rows():
    """旧的全表预聚合 `Index.agg(col, kind)` 也要对 CSV 行成立（一致性）。"""
    csv_t = Table([["g", "v"], [[1, 10], [1, 20], [2, 5]]])
    dict_t = Table([{"g": 1, "v": 10}, {"g": 1, "v": 20}, {"g": 2, "v": 5}])
    for kind in ("sum", "count", "max", "min", "avg"):
        assert csv_t.index(key="g", strategy="all").agg("v", kind) == \
            dict_t.index(key="g", strategy="all").agg("v", kind), kind


# --------------------------------------------------------------------------- #
# 4. 取行入口（6 个）：CSV 行必须还原成 dict，且与 dict 行路径完全相等
# --------------------------------------------------------------------------- #

def test_row_accessors_return_dict_equal_to_dict_row_table():
    csv_t = Table([list(CUSTOMERS_COLS), [list(r) for r in CUSTOMERS_DATA]])
    dict_t = Table([dict(r) for r in CUSTOMERS_DICT])
    ci = csv_t.index(key="id")
    di = dict_t.index(key="id")
    ca = csv_t.index(key="id", strategy="all")
    da = dict_t.index(key="id", strategy="all")
    pred = lambda left, row: left["id"] == row["id"]          # noqa: E731
    left = {"id": 1}

    # --- `gr` / `gar`
    got = ci.gr(1)
    assert type(got) is dict and got == di.gr(1)
    assert ci.gr(9) is di.gr(9) is UNDEF
    assert ca.gar(1) == da.gar(1) == [CUSTOMERS_DICT[0]]
    assert all(type(r) is dict for r in ca.gar(1))
    assert ca.gar(9) == da.gar(9) == []

    # --- `q(col is None)` / `qa(col is None)`
    got = ca.q(1, left, pred, None)
    assert type(got) is dict and got == da.q(1, left, pred, None)
    assert ca.q(2, left, pred, None) is da.q(2, left, pred, None) is UNDEF
    got_all = ca.qa(1, left, pred, None)
    assert got_all == da.qa(1, left, pred, None) == [CUSTOMERS_DICT[0]]
    assert all(type(r) is dict for r in got_all)
    assert ca.qa(2, left, pred, None) == da.qa(2, left, pred, None) == []


def test_row_accessors_return_copies():
    """取整行给的是副本：改返回值不影响表里的 list 行（与 dict 行口径一致）。"""
    csv_t = Table([["id", "tags"], [[1, "x"]]])
    ix = csv_t.index(key="id")
    row = ix.gr(1)
    row["tags"] = "mutated"
    assert csv_t.rows[0] == [1, "x"]
    assert ix.gv(1, "tags") == "x"


def test_range_accessors_return_dict_equal_to_dict_row_table():
    """区间索引的 4 个出口：`pv` / `pr` / `pva` / `pra`，与 dict 行表逐项相等。"""
    csv_t = Table([list(LADDER_CSV[0]), [list(r) for r in LADDER_CSV[1]]])
    dict_t = Table([dict(r) for r in LADDER_DICT])
    cr = csv_t.range(key="lo", hi="hi")
    dr = dict_t.range(key="lo", hi="hi")

    for x in (-1, 30, 120, 2000):
        assert cr.pv(x, "rate") == dr.pv(x, "rate"), x
        assert cr.pr(x) == dr.pr(x), x
        assert cr.pva(x, "rate") == dr.pva(x, "rate"), x
        assert cr.pra(x) == dr.pra(x), x
        got = cr.pr(x)
        assert got is UNDEF or type(got) is dict, x

    assert cr.pv(120, "rate") == 0.08
    assert cr.pr(120) == {"lo": 100, "hi": None, "rate": 0.08}
    assert cr.pva(120, "rate") == [0.08]
    assert cr.pra(-1) == [] and cr.pr(-1) is UNDEF
    # 开放上界（hi=null → +inf）在 CSV 行下同样成立；`pick`/`pick_all` 与
    # dict 行表一样返回**行引用本身**（不是副本），所以 CSV 行拿到的是 list。
    assert cr.pick(2000) is csv_t.rows[1]
    assert dr.pick(2000) is dict_t.rows[1]
    assert cr.pv(2000, "rate") == 0.08
    assert cr.pv(30, "rate") == 0.05
    assert [r["rate"] for r in cr.pra(30)] == [0.05]
    assert cr.spec() == dr.spec()
    assert cr.spec() == ("range", "lo", "strict", "one", "hi")


# --------------------------------------------------------------------------- #
# 5. 策略 × 模式矩阵（one / first / all × strict / loose）
# --------------------------------------------------------------------------- #

def test_strategy_one_first_all_on_csv_rows():
    one = Table([list(DUP_COLS), [list(r) for r in DUP_CSV[1]]])
    with pytest.raises(ValueError, match="右表键重复"):
        one.index(key="id")

    first = one.index(key="id", strategy="first")
    assert first.gr(1) == {"id": 1, "v": "a"}
    assert first.gv(1, "v") == "a"

    every = one.index(key="id", strategy="all")
    assert every.gar(1) == [{"id": 1, "v": "a"}, {"id": 1, "v": "b"}]
    assert every.ga(1, "v") == ["a", "b"]


def test_strict_vs_loose_on_csv_rows():
    csv_t = Table([["id", "v"], [[1, "a"]]])
    dict_t = Table([{"id": 1, "v": "a"}])
    # strict：类型不同不匹配
    assert csv_t.index(key="id", mode="strict").gv("1", "v") is None
    assert dict_t.index(key="id", mode="strict").gv("1", "v") is None
    # loose：两边都按 str 归一后命中
    assert csv_t.index(key="id", mode="loose").gv("1", "v") == "a"
    assert csv_t.index(key="id", mode="loose").gv(1, "v") == "a"
    assert csv_t.index(key="id", mode="loose").gr("1") == \
        dict_t.index(key="id", mode="loose").gr("1") == {"id": 1, "v": "a"}


def test_strategy_and_mode_validation_still_applies():
    t = Table([["id"], [[1]]])
    with pytest.raises(ValueError, match="mode 必须是"):
        t.index(key="id", mode="fuzzy")
    with pytest.raises(ValueError, match="strategy 必须是"):
        t.index(key="id", strategy="many")


# --------------------------------------------------------------------------- #
# 6. 复合键 / 嵌套路径 / 缺失键
# --------------------------------------------------------------------------- #

def test_composite_key_on_csv_rows():
    csv_t = Table([["a", "b", "v"], [[1, "x", "hit"], [1, "y", "miss"]]])
    dict_t = Table([{"a": 1, "b": "x", "v": "hit"}, {"a": 1, "b": "y", "v": "miss"}])
    ci = csv_t.index(key=["a", "b"])
    di = dict_t.index(key=["a", "b"])
    assert ci.gv([1, "x"], "v") == di.gv([1, "x"], "v") == "hit"
    assert ci.gr([1, "x"]) == di.gr([1, "x"]) == {"a": 1, "b": "x", "v": "hit"}
    assert ci.g([1, "z"]) is di.g([1, "z"]) is None
    # tuple 形态的键同样命中
    assert ci.gv((1, "y"), "v") == "miss"
    # 任一分量为 null → 整体不匹配
    assert ci.g([1, None]) is None


def test_composite_key_loose_on_csv_rows():
    csv_t = Table([["a", "b", "v"], [[1, "x", "hit"]]])
    ix = csv_t.index(key=["a", "b"], mode="loose")
    # 探测键的规范化（list→tuple→str）是既有口径，与 dict 行表**完全一致**：
    # 命中的是 [1, "x"] 与 (1, "x")；("1", "x") 与 dict 行表一样落空。
    assert ix.gv([1, "x"], "v") == "hit"
    assert ix.gv((1, "x"), "v") == "hit"
    dict_ix = Table([{"a": 1, "b": "x", "v": "hit"}]).index(
        key=["a", "b"], mode="loose")
    assert ix.gv(("1", "x"), "v") is dict_ix.gv(("1", "x"), "v") is None
    assert ix.spec()[:4] == dict_ix.spec()[:4]


def test_null_key_rows_are_not_indexed_on_csv_rows():
    """`k is None` 永不入桶（旧口径）——CSV 行同样如此。"""
    t = Table([["id", "v"], [[None, "a"], [1, "b"]]])
    ix = t.index(key="id", strategy="all")
    assert ix.ga(1, "v") == ["b"]
    assert ix.gar(None) == []


def test_nested_path_key_is_rejected_for_csv_rows():
    """CSV 行没有嵌套结构：`$.a.b` 形态的右键要显式报错，不能静默返回 None。"""
    t = Table([["a", "v"], [[1, "x"]]])
    with pytest.raises(ValueError, match="没有嵌套结构"):
        t.index(key="$.a.b")


def test_dollar_prefixed_single_key_works_on_csv_rows():
    t = Table([["id", "v"], [[1, "a"]]])
    assert t.index(key="$.id").gv(1, "v") == "a"


def test_unknown_column_matches_dict_row_semantics_on_every_accessor():
    """列名不在列标题内：沿用既有「缺列 → 空」口径，**且与 dict 行表逐项相等**。

    设计取舍（交付里说明）：dict 行表下 `row.get("nope")` 是 `None`，取列入口
    靠 `is not None` 过滤；CSV 行表必须表现成同一件事，否则产物形态会因输入形状
    而变。因此这里**不**报错，而是钉住「两边一模一样」。
    """
    csv_t = Table([["id", "name"], [[1, "Ada"]]])
    dict_t = Table([{"id": 1, "name": "Ada"}])
    c1, d1 = csv_t.index(key="id"), dict_t.index(key="id")
    ca = csv_t.index(key="id", strategy="all")
    da = dict_t.index(key="id", strategy="all")
    pred = lambda left, row: left["id"] == row["id"]          # noqa: E731

    for col in ("nope", "", "id "):                           # 都存在/都不存在
        assert c1.gv(1, col) == d1.gv(1, col)
        assert ca.ga(1, col) == da.ga(1, col)
        assert ca.q(1, {"id": 1}, pred, col) == da.q(1, {"id": 1}, pred, col)
        assert ca.qa(1, {"id": 1}, pred, col) == da.qa(1, {"id": 1}, pred, col)
        assert ca.aggs(1, col, "sum") == da.aggs(1, col, "sum")

    # 钉住具体值，避免「两边都是错的同一个值」也被判过
    assert c1.gv(1, "nope") is None and d1.gv(1, "nope") is None
    assert ca.ga(1, "nope") == da.ga(1, "nope") == []
    assert ca.qa(1, {"id": 1}, pred, "nope") == []
    assert ca.aggs(1, "nope", "sum") == 0
    # 整行入口不受影响：列标题决定 dict 的键，不存在的列名不该凭空出现在行里
    assert "nope" not in c1.gr(1) and "nope" not in d1.gr(1)


# --------------------------------------------------------------------------- #
# 7. prepare / _tm / bind：裸行列表走通 CSV 形状
# --------------------------------------------------------------------------- #

def test_prepare_accepts_csv_shape_table():
    """`dcg.prepare` 的裸行列表入口自动通过 `Table(v)` 吃到 CSV 形状。"""
    tables = {"t": [["id", "name"], [[1, "Ada"], [2, "Bob"]]]}
    bound = prepare([{"table": "t", "key": "id", "mode": "strict",
                      "strategy": "one", "kind": "hash", "hi": None}], tables)
    assert bound["t"].s0.gv(1, "name") == "Ada"
    assert bound["t"].s0.gr(2) == {"id": 2, "name": "Bob"}
    assert bound["t"].columns == ("id", "name")


def test_prepare_range_spec_on_csv_shape_table():
    tables = {"ladder": [list(LADDER_CSV[0]), [list(r) for r in LADDER_CSV[1]]]}
    bound = prepare([{"table": "ladder", "key": "lo", "hi": "hi", "kind": "range",
                      "mode": "strict", "strategy": "one"}], tables)
    assert bound["ladder"].s0.pv(120, "rate") == 0.08


def test_tm_accepts_csv_shape_table():
    """`_tm`（生成码的入口）把 CSV 形状的裸列表包成 Table 并按规格绑槽位。"""
    specs = [{"table": "t", "key": "id", "mode": "strict",
              "strategy": "one", "kind": "hash", "hi": None}]
    bound = _tm({"t": [["id", "name"], [[1, "Ada"]]]}, specs)
    assert bound["t"].s0.gv(1, "name") == "Ada"


def test_prepare_releases_csv_rows_when_keep_rows_false():
    """`keep_rows=False`：`release()` 清 rows，但索引仍能取行（CSV 行同理）。"""
    t = Table([["id", "name"], [[1, "Ada"]]], keep_rows=False)
    bound = prepare([{"table": "t", "key": "id", "mode": "strict",
                      "strategy": "one", "kind": "hash", "hi": None}],
                    {"t": t})
    assert t.rows is None
    assert bound["t"].s0.gv(1, "name") == "Ada"
    assert len(t) == 0
    assert "rows=0" in repr(t)


# --------------------------------------------------------------------------- #
# 8. 端到端：`$lookup` 右表用 CSV 形状 vs dict 形状，结果完全一致
# --------------------------------------------------------------------------- #

def _build(schema):
    dcg.validate(schema)
    src = dcg.generate(schema)
    ns = {}
    exec(compile(src, "<csv-shapes>", "exec"), ns)
    assert "def run(_d,tables=None):" in src
    return ns["run"]


def _schema(fields):
    return {"name": "csv_shapes", "input": {"source": "$"},
            "output": {"shape": "rows"}, "out": {"fields": fields}}


def test_end_to_end_lookup_csv_right_table_matches_dict():
    """最有力的一条：同一个 schema，右表喂 CSV 形状与 dict 形状结果完全相同。"""
    fields = {
        "id": {"type": "int64", "optional": False, "expr": "$.id"},
        "name": {"type": "str", "expr": "$lookup($.cust, 'customers', 'id', 'name')"},
        "rec": {"type": "object", "expr": "$lookup($.cust, 'customers', 'id')"},
    }
    run = _build(_schema(fields))
    csv_out = run(ORDERS_DICT, tables={"customers": CUSTOMERS_CSV})
    dict_out = run(ORDERS_DICT, tables={"customers": CUSTOMERS_DICT})
    assert csv_out == dict_out
    assert csv_out[0] == {"id": 10, "name": "Ada",
                          "rec": {"id": 1, "name": "Ada", "region": "N"}}
    # 整行 `$lookup` 未命中是 `undefined`（旧口径，与 dict 行表一致）
    assert csv_out[2]["name"] is None
    assert csv_out[2]["rec"] is UNDEF


def test_end_to_end_lookup_all_strategy_on_csv_right_table():
    """1:N 取数组：右表 CSV 形状与 dict 形状结果一致。"""
    items = [["order", "sku"], [[10, "A"], [10, "B"]]]
    fields = {
        "id": {"type": "int64", "optional": False, "expr": "$.id"},
        "skus": {"type": "list", "expr":
                 "$lookup($.id, 'items', 'order', 'sku', 'strict', 'all')"},
        "recs": {"type": "list", "expr":
                 "$lookup($.id, 'items', 'order', null, 'strict', 'all')"},
    }
    run = _build(_schema(fields))
    got = run(ORDERS_DICT[:1], tables={"items": items})
    want = run(ORDERS_DICT[:1], tables={"items": [
        {"order": 10, "sku": "A"}, {"order": 10, "sku": "B"}]})
    assert got == want
    assert got[0]["skus"] == ["A", "B"]
    assert got[0]["recs"] == [{"order": 10, "sku": "A"},
                              {"order": 10, "sku": "B"}]


def test_end_to_end_range_lookup_on_csv_ladder():
    """区间 `$lookup`：右表 CSV 阶梯表与 dict 阶梯表结果一致。"""
    orders = [{"amount": 30}, {"amount": 120}, {"amount": 2000}]
    pred = "'$r.lo <= $l.amount and ($r.hi = null or $l.amount < $r.hi)'"
    fields = {
        "amount": {"type": "int64", "optional": False, "expr": "$.amount"},
        "rate": {"type": "float64", "expr":
                 "$lookup($.amount, 'ladder', null, 'rate', 'strict', 'first',"
                 " %s)" % pred},
        "band": {"type": "object", "expr":
                 "$lookup($.amount, 'ladder', null, null, 'strict', 'first',"
                 " %s)" % pred},
    }
    run = _build(_schema(fields))
    csv_out = run(orders, tables={"ladder": LADDER_CSV})
    dict_out = run(orders, tables={"ladder": LADDER_DICT})
    assert csv_out == dict_out
    assert [r["rate"] for r in csv_out] == [0.05, 0.08, 0.08]
    assert csv_out[2]["band"] == {"lo": 100, "hi": None, "rate": 0.08}


def test_end_to_end_lookup_predicate_on_csv_right_table():
    """带谓词的 `$lookup`：谓词里按下标访问右行字段，CSV 行必须也被配成 dict。

    `first` 的桶里只有第一行，谓词不命中就落空（旧口径，与 dict 行表一致）；
    所以这里用 `all` + `$single` 取命中项。
    """
    items = [["order", "sku", "qty"], [[10, "A", 2], [10, "B", 5]]]
    fields = {
        "id": {"type": "int64", "optional": False, "expr": "$.id"},
        "big": {"type": "str", "expr":
                "$single($lookup($.id, 'items', 'order', 'sku', 'strict', 'all',"
                " '$r.qty > 3'))"},
    }
    run = _build(_schema(fields))
    got = run(ORDERS_DICT[:1], tables={"items": items})
    want = run(ORDERS_DICT[:1], tables={"items": [
        {"order": 10, "sku": "A", "qty": 2}, {"order": 10, "sku": "B", "qty": 5}]})
    assert got == want
    assert got[0]["big"] == "B"


def test_end_to_end_lookup_miss_is_null_on_csv_right_table():
    """右表 CSV 形状下未命中同样是 `null`（与 dict 形状一致）。"""
    fields = {
        "id": {"type": "int64", "optional": False, "expr": "$.id"},
        "name": {"type": "str", "expr": "$lookup($.cust, 'customers', 'id', 'name')"},
    }
    run = _build(_schema(fields))
    got = run(ORDERS_DICT[2:], tables={"customers": CUSTOMERS_CSV})
    assert got == [{"id": 12, "name": None}]


# --------------------------------------------------------------------------- #
# 9. 约束守卫：不新增公开符号 / 无 I/O
# --------------------------------------------------------------------------- #

def test_no_new_public_symbols():
    """约束 2：`__all__` 不变，且没有 `Table.from_csv` / `Table.read_csv`。"""
    from dcg.table import __all__ as table_all
    assert table_all == ["Table", "Index", "RangeIndex", "prepare", "bind"]
    assert not hasattr(Table, "from_csv")
    assert not hasattr(Table, "read_csv")
    assert not hasattr(dcg, "from_csv")


def test_csv_shape_is_pure_memory_no_io():
    """约束 3：`Table` 只吃内存嵌套 list——传文件路径/字符串直接报错，不做解析。"""
    with pytest.raises(TypeError, match="无法判别"):
        Table(["id,name", ["1,Ada"]])


# --------------------------------------------------------------------------- #
# 10. task-21：行形态特化（dict 行零额外调用开销）不得改变任何行为
# --------------------------------------------------------------------------- #

def test_index_class_is_chosen_by_row_shape_and_behaviour_is_equal():
    """`Table.index` 按行形态选实现：dict 行走无形态判定的子类，CSV 行走 `Index`。

    两种形态都必须仍然 `isinstance(..., Index)`（`find` / 外部判断依赖它），
    且特化后每个取值入口的结果与 CSV 路径逐项相等——特化只是把分支提到构造期，
    语义不变。
    """
    from dcg.table import Index, _IndexDict

    csv_t = Table([list(CUSTOMERS_COLS), [list(r) for r in CUSTOMERS_DATA]])
    dict_t = Table([dict(r) for r in CUSTOMERS_DICT])
    ci = csv_t.index(key="id")
    di = dict_t.index(key="id")

    # 形态决定实现类；公开父类不变
    assert type(ci) is Index
    assert type(di) is _IndexDict
    assert isinstance(di, Index)
    # 幂等缓存不会因分支而失效
    assert dict_t.index(key="id") is di

    # 取值结果逐项相等（gv / gr / 未命中）
    assert di.gv(1, "name") == ci.gv(1, "name") == "Ada"
    assert di.gv(9, "name") is ci.gv(9, "name") is None
    assert di.gr(1) == ci.gr(1) == CUSTOMERS_DICT[0]
    assert di.gr(9) is ci.gr(9) is UNDEF


def test_range_index_class_is_chosen_by_row_shape_and_behaviour_is_equal():
    """`Table.range` 同理：dict 行用 `_RangeIndexDict`，CSV 行用 `RangeIndex`。

    区间索引的四个入口（`pv` / `pr` / `pva` / `pra`）结果必须完全一致。
    """
    from dcg.table import RangeIndex, _RangeIndexDict

    csv_t = Table([list(LADDER_CSV[0]), [list(r) for r in LADDER_CSV[1]]])
    dict_t = Table([dict(r) for r in LADDER_DICT])
    cr = csv_t.range(key="lo", hi="hi")
    dr = dict_t.range(key="lo", hi="hi")

    assert type(cr) is RangeIndex
    assert type(dr) is _RangeIndexDict
    assert isinstance(dr, RangeIndex)

    # 命中档（含开放上界）与未命中档，两形态逐项相等
    assert dr.pv(30, "rate") == cr.pv(30, "rate") == 0.05
    assert dr.pv(5000, "rate") == cr.pv(5000, "rate") == 0.08
    assert dr.pv(-1, "rate") is cr.pv(-1, "rate") is None
    assert dr.pr(30) == cr.pr(30) == {"lo": 0, "hi": 100, "rate": 0.05}
    assert dr.pr(-1) is cr.pr(-1) is UNDEF
    assert dr.pva(30, "rate") == cr.pva(30, "rate") == [0.05]
    assert dr.pva(-1, "rate") == cr.pva(-1, "rate") == []
    assert dr.pra(30) == cr.pra(30) == [{"lo": 0, "hi": 100, "rate": 0.05}]
    assert dr.pra(-1) == cr.pra(-1) == []
    assert dr.spec() == cr.spec()


def test_specialized_index_aggs_and_predicate_paths_equal_csv():
    """特化后的 `qa` / `aggs` / `agg` 与 CSV 路径结果一致（含未命中与空值跳过）。"""
    rows = [[1, 10], [1, 20], [2, 5]]
    csv_t = Table([["g", "v"], [list(r) for r in rows]])
    dict_t = Table([{"g": 1, "v": 10}, {"g": 1, "v": 20}, {"g": 2, "v": 5}])
    ca = csv_t.index(key="g", strategy="all")
    da = dict_t.index(key="g", strategy="all")
    pred = lambda left, row: left["g"] == row["g"]                # noqa: E731
    left = {"g": 1}

    assert da.qa(1, left, pred, "v") == ca.qa(1, left, pred, "v") == [10, 20]
    assert da.q(1, left, pred, None) == ca.q(1, left, pred, None) == \
        {"g": 1, "v": 10}
    for kind in ("sum", "count", "max", "min", "avg"):
        assert da.aggs(1, "v", kind) == ca.aggs(1, "v", kind), kind
        assert da.aggs(9, "v", kind) == ca.aggs(9, "v", kind), kind
        assert da.agg("v", kind) == ca.agg("v", kind), kind


def test_hand_built_index_still_accepts_both_row_shapes():
    """直接构造 `Index` / `RangeIndex`（不经 `Table.index`）仍对两种形态都正确。

    特化只是 `Table` 在构造期选类；公开类本身保留形态判定，不出现「只能吃一种
    形态」的回归。
    """
    from dcg.table import Index, RangeIndex

    dict_t = Table([dict(r) for r in CUSTOMERS_DICT])
    csv_t = Table([list(CUSTOMERS_COLS), [list(r) for r in CUSTOMERS_DATA]])
    for t in (dict_t, csv_t):
        i = Index(t, "id", "strict", "one")
        assert i.gv(1, "name") == "Ada"
        assert i.gr(1) == CUSTOMERS_DICT[0]
        assert i.gv(9, "name") is None
        assert i.gr(9) is UNDEF
        a = Index(t, "id", "strict", "all")
        assert a.ga(1, "name") == ["Ada"]
        assert a.aggs(1, "name", "count") == 1

    # `RangeIndex(t, lo_key, hi_key)`：`hi` 是「上界列名」而不是上界数值，
    # 所以这里用阶梯表（lo / hi 两列）直接构造。
    ladders = (
        Table([dict(r) for r in LADDER_DICT]),
        Table([list(LADDER_CSV[0]), [list(r) for r in LADDER_CSV[1]]]),
    )
    for t in ladders:
        r = RangeIndex(t, "lo", "hi")
        assert r.pv(30, "rate") == 0.05
        assert r.pr(30) == {"lo": 0, "hi": 100, "rate": 0.05}
        assert r.pva(30, "rate") == [0.05]
        assert r.pra(30) == [{"lo": 0, "hi": 100, "rate": 0.05}]
        assert r.pv(-1, "rate") is None
        assert r.pr(-1) is UNDEF
        assert r.pv(5000, "rate") == 0.08
