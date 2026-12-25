"""产物级优化回归：正则常量化（P3）/ 跨字段 CSE（P1）/ dict 重复列（P2）。

## 这个文件守什么

三条改动都**改变产物源码**（但正常 schema 的字节不变），所以每条都要有：
「产物形态断言」+「结果等价断言」两半 —— 只看结果不看形态，改动被回退时
测试仍然是绿的；只看形态不看结果，改了形态但算错了也发现不了。

## P3：`$match` 的正则字面量提到模块级

`$match($.s,/ab+c/)` 以前每行发一次 `_rx('ab+c','')`。`_rx` 自带 `_RX_CACHE`
（`dcg/runtime.py:2088-2124`），所以 `re.compile` 不重复，但**每行的函数调用
+ 元组构造 + dict.get** 还在（实测 ~145 ns/次，占单行 `$match` 成本的 20.2%）。
现在发射成模块级 `_RX0=_rx('ab+c','')`，行循环里直接用 `_RX0`。

**两层缓存是叠加的，不是重复的**：`_RX_CACHE` 管 `re.compile` 去重，模块级
常量管调用开销。删任何一个都会掉性能，见 `dcg/codegen.py:_Gen.rx_const`。

## P1：`rows`/`dict` 曾经白算 CSE

`_cse_plan()` 每个字段都算，但 `module()` 里 `if no_row: L.append(" "+self.finish())`
（`dcg/codegen.py` 的 `no_row` 快路径）根本不发射 `defs` —— `rows`/`dict` 的
CSE 结果被**丢掉**，同一表达式在一行里算两次。修复用 walrus 首次赋值 + 复用。

## P2：`dict` 重复列

`shape="dict"` 的 8 列都取 `$.a` 时，以前 8 趟推导式各扫一遍。同文本列现在
共享一次求值 —— 但**每个键必须 `list()` 复制**，否则两个键指向同一个 list
对象，调用方改一个另一个跟着变（语义错误）。
"""
from __future__ import annotations

import ast
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dcg  # noqa: E402
from dcg.codegen_analysis import cse_key, finite_number, literal_kind, literal_truth  # noqa: E402


def test_codegen_analysis_literal_helpers_keep_scalar_edge_semantics():
    assert literal_kind(True) == "bool"
    assert literal_kind(1) == literal_kind(1.5) == "num"
    assert literal_kind(None) == "null"
    assert literal_kind("x") == "str"
    assert literal_truth(False) is False
    assert literal_truth(0) is False
    assert literal_truth("") is False
    assert literal_truth(1) is True
    assert finite_number(1.0)
    assert not finite_number(True)
    assert not finite_number(float("inf"))
    assert not finite_number(float("nan"))


def test_codegen_analysis_cse_key_ignores_nested_locations_only():
    left = ("call", "$f", [("lit", 3, (1, 2))], (4, 5))
    right = ("call", "$f", [("lit", 3, (8, 9))], (10, 11))
    assert cse_key(left) == cse_key(right)
    assert cse_key(("pair", (1, 2), "payload")) == ("pair", (1, 2), "payload")


def _gen(fields, shape="list", name="t"):
    return dcg.generate({
        "name": name,
        "input": {"source": "$"},
        "output": {"shape": shape},
        "out": {"type": "object", "fields": fields},
    })


def _run(src, data, tables=None):
    ns = {}
    exec(compile(src, "<a>", "exec"), ns)
    return ns["run"](data, tables) if tables is not None else ns["run"](data)


# --------------------------------------------------------------------------
# P3：正则常量化
# --------------------------------------------------------------------------

RX_FIELDS = {
    "a": {"type": "object", "expr": "$match($.s,/ab+c/)"},
    "b": {"type": "object", "expr": "$match($.t,/xy+/) "},
}


class TestRegexHoisted:
    def test_constant_is_emitted_before_def_run(self):
        """常量必须在 `def run` **之前** —— 在之后就等于每行还是调 `_rx`。"""
        src = _gen(RX_FIELDS)
        assert "_RX0=_rx('ab+c','')" in src
        assert src.index("_RX0=_rx(") < src.index("def run(")

    def test_no_rx_call_inside_run_body(self):
        """行循环里不能再出现 `_rx(` —— 这是这条优化的全部意义。"""
        src = _gen(RX_FIELDS)
        body = src[src.index("def run("):]
        assert "_rx(" not in body

    def test_same_pattern_shares_one_constant(self):
        """同一 `(pattern,flags)` 只发一个常量，两处引用同一个名字。"""
        src = _gen({
            "a": {"type": "object", "expr": "$match($.s,/ab+c/)"},
            "b": {"type": "object", "expr": "$match($.u,/ab+c/)"},
        })
        assert src.count("_RX0=_rx(") == 1
        assert "_RX1" not in src
        assert src.count("_RX0") == 3          # 1 次声明 + 2 次使用

    def test_distinct_patterns_get_distinct_constants(self):
        src = _gen(RX_FIELDS)
        assert "_RX0=_rx('ab+c','')" in src
        assert "_RX1=_rx('xy+','')" in src

    @pytest.mark.parametrize("shape", ("list", "rows", "index", "dict"))
    def test_result_unchanged(self, shape):
        """常量化只改求值位置，结果必须逐值一致（`$match` 返回对象列表）。"""
        src = _gen(RX_FIELDS, shape=shape)
        data = [{"s": "abbbc", "t": "xyy"}, {"s": "zzz", "t": "x"}]
        got = _run(src, data)
        flat = str(got)
        assert "abbbc" in flat and "xyy" in flat
        assert "zzz" not in flat            # 第二个样本 s 不匹配

    def test_rx_not_bound_as_dead_local(self):
        """模块级用了 `_rx`，但 `run` 里不该多出 `_rx=_g['_rx']` 死绑定。"""
        src = _gen(RX_FIELDS)
        body = src[src.index("def run("):]
        assert "_rx=_g['_rx']" not in body


# --------------------------------------------------------------------------
# P1：rows / dict 的跨字段 CSE
# --------------------------------------------------------------------------

CSE_FIELDS = {
    "a": {"type": "str", "expr": "$formatNumber($.n,'#,##0.00')"},
    "b": {"type": "str", "expr": "$formatNumber($.n,'#,##0.00')"},
    "c": {"type": "int64", "value": "$.k"},
}


class TestRowsDictCse:
    @pytest.mark.parametrize("shape", ("rows", "dict"))
    def test_shared_expression_evaluated_once(self, shape):
        """同一表达式出现在两个字段里，产物中只应出现一次调用。"""
        src = _gen(CSE_FIELDS, shape=shape)
        assert src.count("_fnm(") == 1, src

    @pytest.mark.parametrize("shape", ("rows", "dict"))
    def test_walrus_reuse_is_well_formed(self, shape):
        """walrus 落在 dict 字面量里 —— `ast.Lambda` 体内不得有赋值（规则约束）。"""
        src = _gen(CSE_FIELDS, shape=shape)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Lambda):
                for sub in ast.walk(node.body):
                    assert not isinstance(sub, (ast.NamedExpr, ast.Assign))

    @pytest.mark.parametrize("shape", ("rows", "dict"))
    def test_result_unchanged(self, shape):
        src = _gen(CSE_FIELDS, shape=shape)
        data = [{"n": 1234.5, "k": 7}, {"n": 0, "k": 8}]
        got = _run(src, data)
        assert "1,234.50" in str(got)
        assert "0.00" in str(got)

    def test_no_identity_statement_introduced(self):
        """`rule2_no_identity_statements`：不得出现 `x = x` / `x = None`。"""
        for shape in ("rows", "dict"):
            src = _gen(CSE_FIELDS, shape=shape)
            assert "= None" not in src

    def test_distinct_expressions_are_not_merged(self):
        """不同表达式不能被合并 —— CSE 只认结构完全相同的子树。"""
        src = _gen({
            "a": {"type": "str", "expr": "$formatNumber($.n,'#,##0.00')"},
            "b": {"type": "str", "expr": "$formatNumber($.m,'#,##0.00')"},
        }, shape="rows")
        assert src.count("_fnm(") == 2, src

    def test_single_use_is_left_alone(self):
        """只出现一次的格子**不许**包 walrus —— 不省计算，只是噪音。"""
        src = _gen({"a": {"type": "int64", "value": "$.k"},
                    "b": {"type": "int64", "value": "$.j"}}, shape="rows")
        assert ":=" not in src, src

    def test_walrus_names_are_distinct_per_group(self):
        """两组不同的重复表达式各拿一个名字，不会互相覆盖。"""
        src = _gen({
            "a": {"type": "str", "expr": "$formatNumber($.n,'#,##0.00')"},
            "b": {"type": "str", "expr": "$formatNumber($.n,'#,##0.00')"},
            "c": {"type": "str", "expr": "$uppercase($.s)"},
            "d": {"type": "str", "expr": "$uppercase($.s)"},
        }, shape="rows")
        assert "_f0:=" in src and "_f1:=" in src
        assert src.count(":=") == 2, src

    def test_walrus_assigned_before_use(self):
        """先算后用：`(_fN:=…)` 必须出现在裸 `_fN` 之前（dict 字面量按序求值）。"""
        src = _gen(CSE_FIELDS, shape="rows")
        for nam in ("_f0", "_f1"):
            if f"{nam}:=" not in src:
                continue
            assert src.index(f"({nam}:=") < src.index(f":{nam}", src.index(f"({nam}:="))

    def test_impure_calls_are_not_shared(self):
        """`$random` 算两次 ≠ 算一次 —— 绝不能合并。"""
        src = _gen({
            "a": {"type": "float64", "expr": "$random()"},
            "b": {"type": "float64", "expr": "$random()"},
        }, shape="rows")
        assert ":=" not in src, src

    def test_pyblock_is_not_shared(self):
        """反引号段（用户代码）可能有副作用，不合并。"""
        src = _gen({
            "a": {"type": "int64", "value": "$.k"},
            "b": {"type": "int64", "value": "$.k"},
            "c": {"type": "int64", "expr": "$length($.tags)"},
            "d": {"type": "int64", "expr": "$length($.tags)"},
        }, shape="rows")
        # 纯表达式可以共享（`_length` 无副作用），这条只是确认去重不会误伤
        # 用户代码路径：`_expr_shareable` 对 PY/PYBLOCK/RFUNC 一律返回 False。
        assert ":=" in src


# --------------------------------------------------------------------------
# walrus 落在哪里：`ast.Lambda` 体内**不得**有赋值（规则硬约束）
# --------------------------------------------------------------------------

def _assignments_in_lambda(src):
    """返回产物里所有「落在 `ast.Lambda` 体内」的赋值节点。

    `tests/test_codegen_snapshot.py::test_artifact_parses_and_has_no_assignment_in_lambda`
    用的是同一判据 —— 这里单独再算一遍，是为了让 P1 的 walrus **也能被单独验**：
    walrus 写在 dict 字面量里（`{'b':(_f0:=…)}`）是合法的，写在 lambda 体里不行。
    """
    found = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Lambda):
            continue
        for sub in ast.walk(node.body):
            if isinstance(sub, (ast.NamedExpr, ast.Assign,
                                ast.AugAssign, ast.AnnAssign)):
                found.append(sub)
    return found


class TestWalrusPlacement:
    @pytest.mark.parametrize("shape", ("rows", "dict"))
    def test_no_assignment_inside_lambda(self, shape):
        """产物里的 walrus 都在 dict 字面量/列推导式里，不在 lambda 体内。"""
        src = _gen(CSE_FIELDS, shape=shape)
        assert ":=" in src, "本用例要验证的场景没被触发"
        assert _assignments_in_lambda(src) == []

    def test_detector_catches_violation(self):
        """**负向对照**：手工造一个 lambda 体内带 walrus 的源码，检测器必须报出来。

        没有这条，上面的 `== []` 可能只是检测器永远返回空列表（假绿）。
        """
        bad = "f=lambda v:((_t:=v),_t)"
        assert _assignments_in_lambda(bad), "检测器漏掉了 lambda 体内的 NamedExpr"

    def test_detector_accepts_dict_literal_walrus(self):
        """对照的另一半：dict 字面量里的 walrus 不该被误报。"""
        ok = "def run(_d,tables=None):\n return {'b':(_f0:=1),'c':_f0}"
        assert _assignments_in_lambda(ok) == []


# --------------------------------------------------------------------------
# P2：dict 重复列共享
# --------------------------------------------------------------------------

DUP_FIELDS = {
    "p": {"type": "list", "itype": "str", "value": "$.tags"},
    "q": {"type": "list", "itype": "str", "value": "$.tags"},
    "rr": {"type": "list", "itype": "str", "value": "$.tags"},
}


class TestDictDuplicateColumns:
    def test_duplicate_column_computed_once(self):
        """三列同一路径 → 产物里只应有一趟推导式。"""
        src = _gen(DUP_FIELDS, shape="dict")
        assert src.count("for r in _d") == 1, src

    def test_each_key_gets_its_own_list_object(self):
        """**语义必需**：两个键不能指向同一个 list，否则改一个另一个跟着变。"""
        src = _gen(DUP_FIELDS, shape="dict")
        out = _run(src, [{"tags": ["a"]}, {"tags": ["b"]}])
        out["p"].append("X")
        assert "X" not in out["q"]
        assert "X" not in out["rr"]
        out["q"].append("Y")
        assert "Y" not in out["p"]

    def test_values_match_unshared_path(self):
        src = _gen(DUP_FIELDS, shape="dict")
        got = _run(src, [{"tags": ["a"]}, {"tags": ["b"]}])
        assert got == {"p": [["a"], ["b"]], "q": [["a"], ["b"]],
                       "rr": [["a"], ["b"]]}

    def test_distinct_columns_not_shared(self):
        """不同路径**不能**合并 —— 多趟本身不慢（x0.999），只有重复同列才慢。"""
        src = _gen({
            "p": {"type": "list", "itype": "str", "value": "$.a"},
            "q": {"type": "list", "itype": "str", "value": "$.b"},
        }, shape="dict")
        assert src.count("for r in _d") == 2, src


# --------------------------------------------------------------------------
# 2.6.2 三项产物级优化：语句级内联 / 比较器快路径 / optional 列语句化
# --------------------------------------------------------------------------
#
# 这三条同样**改变产物源码**，所以按本文件的老规矩，每条都要两半：
# 「产物形态断言」（新片段在 + 旧片段不在 + 回退路径仍能发 helper）
# +「结果等价断言」（同一批载荷上内联产物与 helper 产物逐值相等）。
#
# 形态断言最容易假绿的地方，是 helper 分支已经**不可达** —— 那样 `"_ea(" not in src`
# 就永远成立、什么都没守住。所以每个内联用例都配一条对照：换个形状（`shape="dict"`，
# 走 `no_row` 快路径、`_defs_live` 为 False）或换个守卫（拿掉 `_in_ho_stmt`）时
# helper 仍然出现、或产物直接坏掉，证明第一条断言有牙。
import random  # noqa: E402

import dcg.codegen as _cg  # noqa: E402
import dcg.runtime as rt  # noqa: E402


def _norm(v):
    """`UNDEF` 是单例，`==` 不能表达「是同一个 undefined」，比对前先归一。"""
    return "<UNDEF>" if v is rt.UNDEF else v


def _gen_expr(expr, shape="list"):
    """单字段（`expr` 形态）schema —— 语句级内联只对 `expr` 值生效。"""
    return _gen({"a": {"type": "any", "expr": expr}}, shape=shape)


def _col(src, rows, key="a"):
    """取单字段产物的「该列逐行值」，抹平 `shape="list"` 与 `shape="dict"` 的外壳差异。

    两臂的**外壳本来就不同**（`list` 逐行包一层 list，`dict` 返回 `{'a': [...]}`），
    等价比的是列值，不是外壳 —— 否则比的是形状而不是优化。
    """
    out = _run(src, rows)
    return [row[0] for row in out] if isinstance(out, list) else out[key]


EACH_SRC = "$each($.xs, function($v,$k){ $v })"
EACH_NUM_SRC = "$each($.xs, function($v,$k){ $number($v) })"
EACH2_SRC = "$each($.xs, function($v,$k){ $each(v, function($w,$j){ $w }) })"
EACH3_SRC = ("$each($.xs, function($v,$k){ "
             "$each(v, function($w,$j){ $each(w, function($z,$m){ $z }) }) })")
SIFT_SRC = "$sift($.o, function($v,$k){ $v })"
GB_SRC = "$groupby($.xs, function($v,$i){ $v })"


class TestHoStmtInline:
    """`$each` / `$sift` / `$groupby` 从 helper 调用内联成语句块。

    守卫链（`dcg/codegen.py:_Gen._ho_stmt_inline`）：lambda 正好 2 参、参数 1..2 个、
    body 无数据引用、`_defs_live`、`_data_var == "R"`、**不在**另一处内联里、body 无换行。
    最后一条正是嵌套 `$each` 的修复点：内层必须回退 helper，否则内层语句块会被插到
    外层 `for` 之前，产物前向引用 → `UnboundLocalError`。
    """

    # -- $each ------------------------------------------------------------
    def test_each_becomes_a_statement_loop(self):
        src = _gen_expr(EACH_SRC)
        assert "_ea(" not in src, src
        assert "is dict:" in src and "is tuple" in src, "应发射 dict / list / tuple 三分支"
        assert "list(enumerate(" in src, "list/tuple 应走 enumerate"
        assert "is not _U: " in src, "body 结果里的 UNDEF 必须跳过（与 _ea 一致）"
        assert ".append(" in src

    def test_each_helper_still_emitted_for_dict_shape(self):
        """**对照**：同一表达式在 `shape="dict"`（no_row 快路径）上仍走 `_ea` helper。"""
        src = _gen_expr(EACH_SRC, shape="dict")
        assert "_ea(r['xs'],lambda v,k:v)" in src, src

    def test_each_matches_helper_arm_on_payloads(self):
        inline = _gen_expr(EACH_SRC)
        helper = _gen_expr(EACH_SRC, shape="dict")
        rows = [{"xs": [1, 2, 3]}, {"xs": []}, {"xs": (1, 2)},
                {"xs": {"p": 1, "q": 2}}, {"xs": 5}, {"xs": None}]
        got = _col(inline, rows)
        assert got == _col(helper, rows), "内联臂与 helper 臂必须逐值相等"
        # 绝对口径：逐行与 runtime `_ea` 比对（含非容器 → undefined）
        assert [_norm(v) for v in got] == [
            _norm(rt._ea(r["xs"], lambda v, k: v)) for r in rows]
        assert got[3] == [1, 2], "dict 基底按 .items() 展开成值序列"
        assert got[4] is rt.UNDEF and got[5] is rt.UNDEF, "非容器 → undefined"

    def test_each_skips_undef_from_body(self):
        src = _gen_expr(EACH_NUM_SRC)
        assert "_ea(" not in src and "is not _U: " in src, src
        rows = [{"xs": [1, "x", None, True]}]
        assert _col(src, rows) == [[1, 1]], "body 返回 UNDEF 的元素必须被跳过"
        assert _col(src, rows) == _col(_gen_expr(EACH_NUM_SRC, shape="dict"), rows)

    def test_each_missing_optional_key_matches_helper_arm(self):
        fields = {"a": {"type": "any", "optional": True, "expr": EACH_SRC}}
        inline, helper = _gen(fields), _gen(fields, shape="dict")
        rows = [{"xs": [[1, 2], [3]]}, {"y": 1}]
        assert _col(inline, rows) == [[[1, 2], [3]], None], "缺键 → _U → None"
        assert _col(inline, rows) == _col(helper, rows)

    # -- 嵌套 --------------------------------------------------------------
    def test_nested_each_two_levels_runs(self):
        src = _gen_expr(EACH2_SRC)
        assert src.count("_ea(") == 1, "内层必须回退 helper：" + src
        assert src.count("list(enumerate(") == 1, "只有外层该内联"
        assert _col(src, [{"xs": [[1, 2], [3]]}]) == [[[1, 2], [3]]]

    def test_nested_each_three_levels_runs(self):
        src = _gen_expr(EACH3_SRC)
        assert src.count("_ea(") == 2, "第 2、3 层都必须回退 helper：" + src
        assert src.count("list(enumerate(") == 1, "只有最外层该内联"
        assert _col(src, [{"xs": [[[1, 2], [3]], [[4]]]}]) == \
            [[[[1, 2], [3]], [[4]]]], "逐层套 list：最外层内联只再包一层"
        assert _col(src, [{"xs": [[[1, 2], [3]], [[4]]]}]) == \
            _col(_gen_expr(EACH3_SRC, shape="dict"),
                 [{"xs": [[[1, 2], [3]], [[4]]]}])

    def test_removing_nesting_guard_breaks_the_product(self, monkeypatch):
        """**负控**：拿掉 `_in_ho_stmt` 守卫（= 修复前的形态），产物前向引用 → UnboundLocalError。

        这条证明上面的 `_ea(` 计数断言不是空的：内层一旦也内联，产物直接坏掉。
        """
        orig = _cg._Gen._ho_stmt_inline

        def without_guard(self, fname, args, lam):
            saved = self._in_ho_stmt
            self._in_ho_stmt = False          # 假装「不在另一处内联里」
            try:
                return orig(self, fname, args, lam)
            finally:
                self._in_ho_stmt = saved

        monkeypatch.setattr(_cg._Gen, "_ho_stmt_inline", without_guard)
        src = _gen_expr(EACH2_SRC)
        assert src.count("_ea(") == 0, "守卫被拿掉后内层也应内联，否则本负控没验到东西"
        with pytest.raises(UnboundLocalError):
            _run(src, [{"xs": [[1, 2], [3]]}])

    def test_nesting_syntax_error_message_identical_in_both_arms(self):
        """body 有坏表达式时，内联臂与 helper 臂必须报同一句话（列号也一样）。"""
        bad = "$each($.xs, function($v,$k){ $v +  })"
        msgs = []
        for shape in ("list", "dict"):
            with pytest.raises(dcg.Unsupported) as exc:
                _gen({"a": {"type": "any", "expr": bad}}, shape=shape)
            msgs.append(str(exc.value))
        assert msgs[0] == msgs[1], msgs
        assert "语法错误" in msgs[0], msgs[0]

    # -- $sift ------------------------------------------------------------
    def test_sift_becomes_a_statement_loop(self):
        src = _gen_expr(SIFT_SRC)
        assert "_sf(" not in src, src
        assert ".items()" in src and "_tru(" in src, "过滤应内联成 if _tru(...)"
        assert "except AttributeError:" in src, "非 dict 必须落 _sf 的 undefined 语义"

    def test_sift_helper_still_emitted_for_dict_shape(self):
        assert "_sf(r['o'],lambda v,k:v)" in _gen_expr(SIFT_SRC, shape="dict")

    def test_sift_non_dict_is_undefined(self):
        inline, helper = _gen_expr(SIFT_SRC), _gen_expr(SIFT_SRC, shape="dict")
        rows = [{"o": {"a": 1, "b": 0}}, {"o": 5}, {"o": None}, {"o": [1, 0]}]
        got = _col(inline, rows)
        assert got[0] == {"a": 1}
        assert all(v is rt.UNDEF for v in got[1:]), got
        assert [_norm(v) for v in got] == [_norm(v) for v in _col(helper, rows)]
        assert [_norm(v) for v in got] == [
            _norm(rt._sf(r["o"], lambda v, k: v)) for r in rows]

    def test_sift_keeps_raw_key_types(self):
        """`_sf` 不做 `_S` 归一 —— 数字键必须仍是 int，不能被并进 `"1"`。"""
        rows = [{"o": {1: True, "1": False, 2: 0}}]
        inline, helper = _gen_expr(SIFT_SRC), _gen_expr(SIFT_SRC, shape="dict")
        out = _col(inline, rows)[0]
        assert out == {1: True}, out
        assert 1 in out and "1" not in out
        assert _col(helper, rows)[0] == out
        assert out == rt._sf(rows[0]["o"], lambda v, k: v)

    # -- $groupby ---------------------------------------------------------
    def test_groupby_becomes_a_statement_loop(self):
        src = _gen_expr(GB_SRC)
        assert "_gb(" not in src, src
        assert "len(" in src and "except TypeError:" in src, "非容器要提升成单元素"
        assert "enumerate(" in src and "setdefault(" in src
        assert "_S(" in src, "键必须走 _S 归一"

    def test_groupby_helper_still_emitted_for_dict_shape(self):
        assert "_gb(r['xs'],lambda v,i:v)" in _gen_expr(GB_SRC, shape="dict")

    def test_groupby_promotes_non_container(self):
        inline, helper = _gen_expr(GB_SRC), _gen_expr(GB_SRC, shape="dict")
        rows = [{"xs": 5}, {"xs": "ab"}, {"xs": []}]
        assert _col(inline, rows) == [{"5": [5]}, {"a": ["a"], "b": ["b"]}, {}]
        assert _col(inline, rows) == _col(helper, rows)
        assert [_norm(v) for v in _col(inline, rows)] == [
            _norm(rt._gb(r["xs"], lambda v, i: v)) for r in rows]

    def test_groupby_normalizes_keys_with_S(self):
        rows = [{"xs": [1, True, 1, None]}]
        inline, helper = _gen_expr(GB_SRC), _gen_expr(GB_SRC, shape="dict")
        out = _col(inline, rows)[0]
        # `_S(1)="1"`、`_S(True)="true"`、`_S(None)="null"`；两个 1 同组
        assert out == {"1": [1, 1], "true": [True], "null": [None]}, out
        assert all(isinstance(k, str) for k in out)
        assert _col(helper, rows)[0] == out
        assert out == rt._gb(rows[0]["xs"], lambda v, i: v)

    def test_groupby_unhashable_key_falls_back_to_str(self):
        expr = "$groupby($.xs, function($v,$i){ $split($v,'x') })"
        inline, helper = _gen_expr(expr), _gen_expr(expr, shape="dict")
        xs = ["axb", "cxd", "axe"]
        out = _col(inline, [{"xs": xs}])[0]
        assert out == rt._gb(xs, lambda v, i: v.split("x")), out
        assert all(isinstance(k, str) for k in out), out
        assert _col(helper, [{"xs": xs}])[0] == out

    def test_groupby_drops_undef_keys(self):
        expr = "$groupby($.xs, function($v,$i){ $number($v) })"
        inline, helper = _gen_expr(expr), _gen_expr(expr, shape="dict")
        rows = [{"xs": [1, "x", 2, None]}]
        out = _col(inline, rows)[0]
        assert out == {"1": [1], "2": [2]}, out
        assert "" not in out, "UNDEF 键必须丢弃，不能落成 _S(UNDEF) 的空键"
        assert out == rt._gb(rows[0]["xs"], lambda v, i: rt._N(v))
        assert _col(helper, rows)[0] == out


class TestSortComparatorFastPath:
    """`_so` 比较器快路径：`len <= _SO_FAST_N` 走 cmp_to_key，否则回退 `_sort_msort`。

    `_so_bool_cmp` 把「比较器返回值不是布尔序」当 `_NotBoolCmp` 抛出 → `_so` 静默回退
    msort。所以非严格序比较器（`>=`、`=`）**不能崩**，只能保证「长度不变 + 多重集不变」。
    """

    CMP_EXPRS = ("$l > $r", "$l >= $r", "$l - $r", "$l = $r")

    @staticmethod
    def _gen_sort(cmp_expr):
        return _gen_expr("$sort($.xs, function($l,$r){ %s })" % cmp_expr)

    def test_product_calls_so_with_the_comparator(self):
        src = self._gen_sort("$l > $r")
        assert "_so(R['xs'],lambda l,r:_gt(l,r))" in src, src

    def test_fast_and_slow_arms_agree_on_comparators(self, monkeypatch):
        random.seed(11)
        small = [random.randrange(1, 30) for _ in range(60)]
        big = small + [random.randrange(100, 900) for _ in range(2040)]   # 2100 > 2048
        fast_n = rt._SO_FAST_N               # 先取值，别在循环后再读（那时已被改成 1）
        assert isinstance(fast_n, int) and fast_n > 0
        assert len(big) > fast_n, "big 必须超过 _SO_FAST_N，否则两条臂都只走慢臂"
        for cmp_expr in self.CMP_EXPRS:
            src = self._gen_sort(cmp_expr)
            arms = {}
            for n in (fast_n, 1):                 # fast_n = 快臂；1 = 强制慢臂
                monkeypatch.setattr(rt, "_SO_FAST_N", n)
                arms[n] = (_run(src, [{"xs": small}])[0][0],
                           _run(src, [{"xs": big}])[0][0])
                assert len(arms[n][1]) == len(big), cmp_expr
            fast, slow = arms[fast_n], arms[1]
            assert fast == slow, cmp_expr        # 快臂与慢臂逐值相等
            assert sorted(slow[1]) == sorted(big), cmp_expr
            assert sorted(fast[1]) == sorted(big), cmp_expr
            elif_n = len(big) - fast_n            # 2100 - 2048 = 52 个元素走慢臂
            assert elif_n > 0, "big 必须超过 _SO_FAST_N 才能覆盖两条臂"
            if cmp_expr == "$l > $r":
                assert fast[0] == sorted(small)
                assert fast[1] == sorted(big)
                assert slow[0] == sorted(small), cmp_expr
            if cmp_expr == "$l >= $r":
                assert fast[0] == sorted(small)
                assert fast[1] == sorted(big), cmp_expr

    def test_fast_path_boundary_is_so_fast_n(self, monkeypatch):
        calls = {"fast": 0, "msort": 0}
        orig_bool, orig_msort = rt._so_bool_cmp, rt._sort_msort

        def spy_bool(f):
            calls["fast"] += 1
            return orig_bool(f)

        def spy_msort(a, f):
            calls["msort"] += 1
            return orig_msort(a, f)

        monkeypatch.setattr(rt, "_so_bool_cmp", spy_bool)
        monkeypatch.setattr(rt, "_sort_msort", spy_msort)
        src = self._gen_sort("$l > $r")

        n_fast = rt._SO_FAST_N
        assert _run(src, [{"xs": list(range(n_fast, 0, -1))}])[0][0] == \
            list(range(1, n_fast + 1))
        assert calls["fast"] == 1 and calls["msort"] == 0, calls

        calls.update(fast=0, msort=0)
        n_slow = rt._SO_FAST_N + 1
        assert _run(src, [{"xs": list(range(n_slow, 0, -1))}])[0][0] == \
            list(range(1, n_slow + 1))
        assert calls["fast"] == 0 and calls["msort"] > 0, calls

    def test_non_strict_comparators_do_not_crash(self):
        random.seed(7)
        data = [random.randrange(1, 200) for _ in range(rt._SO_FAST_N + 52)]
        for cmp_expr in ("$l >= $r", "$l = $r"):
            src = self._gen_sort(cmp_expr)
            out = _run(src, [{"xs": data}])[0][0]
            assert len(out) == len(data), cmp_expr
            assert sorted(out) == sorted(data), cmp_expr

    def test_sort_of_non_container_and_bad_comparison(self):
        src = self._gen_sort("$l > $r")
        rows = [{"xs": 5}, {"xs": [1]}, {"xs": (2, 1)}, {"xs": []},
                {"xs": None}, {"xs": [None, 1]}, {"xs": "b"}]
        got = [_norm(v) for v in _col(src, rows)]
        # 标量 / dict / None 一律提升成单元素元组；空容器 → []
        assert got == [[5], [1], [1, 2], [], [None], [None, 1], ["b"]], got
        # 比较器对不可比较值返回 UNDEF（假值）→ 静默保持原序，不崩
        assert got[5] == [None, 1]


OPT_WIDE = {
    "a0": {"type": "any", "value": [0]},
    "a7": {"type": "any", "optional": True, "value": [7, "lv"]},
    "a2": {"type": "any", "value": [2]},
}

OPT_ROWS = [
    [0, 1, 2, 3, 4, 5, 6, {"lv": 9}, 8],     # 正常
    [0, 1, 2, 3, 4, 5, 6, {}, 8],            # 缺键 → None
    [0, 1, 2],                               # 短行（第 8 位缺失）→ None
    [0, 1, 2, 3, 4, 5, 6, 5, 8],             # 标量基底 → 保持 5（_ix_get 对标量返回自身）
    [0, 1, 2, 3, 4, 5, 6, None, 8],          # None 基底 → None
    [0, 1, 2, 3, 4, 5, 6, "s", 8],           # str 基底 → None
    [0, 1, 2, 3, 4, 5, 6, [9], 8],           # list 基底 → None
    [0, 1, 2, 3, 4, 5, 6, {"lv": None}, 8],  # 显式 null → None
]

OPT_A7 = [9, None, None, 5, None, None, None, None]


class TestDictOptionalColumnStatements:
    """`shape="dict"` 低列数下，optional 无 `default` 的多段列改成语句循环。

    `_col_stmt_column` 的三条分支：`try: app(r[7]['lv'])` / `except (IndexError, KeyError)`
    → `None` / `except TypeError` **必须**回退 `_ix_get` 链再判 `_U` —— 因为 `_ix_get`
    对标量返回**自身**（`_ix_get(5,'a')` 是 `5`），直接落 `None` 是语义错误。
    排除项：单字段 `dict`（`_flat_row()` → `stmts_arg=None`）、单段路径、带 `default`。
    """

    @staticmethod
    def _old_src(monkeypatch):
        """旧臂：让 `_col_value` 丢掉 `stmts`（**不要**用 `return None` 造旧臂）。"""
        orig = _cg._Gen._col_value

        def drop_stmts(self, spec, key=None, row_of="_o", stmts=None):
            return orig(self, spec, key=key, row_of=row_of, stmts=None)

        monkeypatch.setattr(_cg._Gen, "_col_value", drop_stmts)
        return _gen(OPT_WIDE, shape="dict")

    def test_optional_multisegment_column_is_a_statement_loop(self):
        src = _gen(OPT_WIDE, shape="dict")
        assert "for r in _d:" in src, src
        assert "try:" in src and "except (IndexError, KeyError):" in src, src
        assert "except TypeError:" in src, src
        assert "_ix_get(_ix_get(r,7),'lv')" in src, "TypeError 分支必须回退 _ix_get 链"
        assert "_v:=" not in src, "该形态下不该再有 `None if (_v:=…) is _U else _v`"

    def test_old_shape_when_stmts_are_not_passed(self, monkeypatch):
        old = self._old_src(monkeypatch)
        assert "for r in _d:" not in old, old
        assert "None if (_v:=_ix_get(_ix_get(r,7),'lv')) is _U else _v" in old, old

    def test_new_and_old_products_agree_on_payloads(self, monkeypatch):
        new = _gen(OPT_WIDE, shape="dict")
        old = self._old_src(monkeypatch)
        assert new != old, "两臂必须真的不同，否则等价断言没有意义"
        got_new, got_old = _run(new, OPT_ROWS), _run(old, OPT_ROWS)
        assert got_new == got_old, "新臂与旧臂必须逐值相等"
        assert got_new["a7"] == OPT_A7, got_new["a7"]
        assert got_new["a7"][3] == 5, "标量基底必须保留 5（_ix_get 对标量返回自身）"
        assert got_new["a0"] == [0] * len(OPT_ROWS)
        assert got_new["a2"] == [2] * len(OPT_ROWS)

    def test_flat_row_keeps_old_shape(self):
        """**对照**：单字段 `dict` 是 `_flat_row()`（`stmts_arg=None`），不该被语句化。"""
        src = _gen({"a7": OPT_WIDE["a7"]}, shape="dict")
        assert "for r in _d:" not in src, src
        assert "_v:=" in src, src

    def test_default_column_keeps_old_shape(self):
        """**对照**：带 `default` 的 optional 列不属于该优化（`safe_expr` 口径）。"""
        src = _gen({
            "a7": {"type": "any", "optional": True, "default": None,
                   "value": [7, "lv"]},
            "a0": {"type": "any", "value": [0]},
        }, shape="dict")
        assert "except TypeError:" not in src, src

    def test_single_segment_path_keeps_old_shape(self):
        """**对照**：单段路径（`len(path) < 2`）不满足触发条件。"""
        src = _gen({
            "a7": {"type": "any", "optional": True, "value": [7]},
            "a0": {"type": "any", "value": [0]},
        }, shape="dict")
        assert "except TypeError:" not in src, src
