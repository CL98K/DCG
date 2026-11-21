# -*- coding: utf-8 -*-
"""产物插入顺序回归：`def_at` / `pro_at` / `bind_at` 三个锚点必须同步平移。

背景（bug 18）：`module()` 尾段把模块级代码插到 `def run` 之前（`py{}` 辅助函数、
`_RX0=_rx(...)` 正则常量、`_SP=[...]` 槽位规格、`_g=globals()`），又要把函数体代码插到
`def run` 之后（`_T=` / `_iN=` 槽位绑定、局部 `_g[...]` 绑定）。两类插入都靠列表下标
（`L.insert(index, ...)`）定位，**任何一次插入都会让后续下标 +1**。

历史缺陷：`_rx_consts` 段与 `late_blocks` 段插入后只平移了 `def_at` 和 `bind_at`，
漏了 `pro_at`。于是单独 `$match` 或单独 `$lookup` 都没事，两者同现时 `_T=` / `_i0=`
被插到 `def run` 那一行**之前**，落到模块级 —— 产物 `IndentationError: unexpected indent`。

这个文件把六种组合钉成端到端用例：每种都要求 `compile(src)` 成功、`run()` 结果**精确相等**，
外加一条结构性断言（`_T=` / `_iN=` 必须在 `def run` 之后，且缩进恰好 1 个空格）。
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import dcg                                              # noqa: E402
from dcg.runtime import UNDEF                           # noqa: E402

# --------------------------------------------------------------------------- #
# 素材：四个能各自触发不同插入段的字段
# --------------------------------------------------------------------------- #
# 触发 `_rx_consts`（模块级 `_RX0=_rx(...)`）+ 局部绑定 `_mt`
RX = {"type": "any", "expr": "$match($.s,/ab+c/)"}
# 触发 `lookups`（模块级 `_SP=[...]` + 函数体 `_T=` / `_i0=`）
LOOK = {"type": "any", "expr": "$lookup($.cust,'customers','id','name')"}
# 只触发局部绑定（`_g=globals()` + ` _ex=_g['_ex']`），不产生模块级常量
BIND = {"type": "any", "expr": "$exists($.a)"}
# 触发 `late_blocks`（py{} 辅助函数，插在 py_tail 处，仍在 `def run` 之前）
PY = {"type": "any", "expr": "py{ return int($.a) }"}

ROWS = [{"cust": 1, "s": "abbbc", "a": 1}, {"cust": 2, "s": "x", "a": 2}]
TABLES = {"customers": [{"id": 1, "name": "Ada"}, {"id": 2, "name": "Bob"}]}

# `$match` 命中返回匹配描述列表，不命中返回 UNDEF（不是布尔）
HIT = [{"match": "abbbc", "index": 0, "groups": []}]
MISS = UNDEF

# 函数体注入行的形态：` _T=...` / ` _iN=...`（pro_at 段）、` _xxx=_g[...]`（bind_at 段）
_BODY_RE = re.compile(r"^ _[A-Za-z_][A-Za-z_0-9]*=")


def _schema(fields):
    return {"name": "insert_order", "input": {"source": "$"},
            "output": {"shape": "rows"}, "out": {"fields": fields}}


def _gen(fields):
    schema = _schema(fields)
    dcg.validate(schema)
    return dcg.generate(schema)


def _exec(src):
    """编译并 exec；`compile()` 失败会直接把 SyntaxError 抛给用例，即回归失败。"""
    ns = {}
    exec(compile(src, "<insert_order>", "exec"), ns)
    return ns


def _assert_no_module_level_body_statements(src):
    """结构断言：函数体注入的行必须在 `def run` 之后，且缩进恰好 1 个空格。

    覆盖两类注入点：
    * `pro_at` 段：` _T=_dot(tables,_SP)` / ` _iN=_T[...]`（`$lookup` 槽位绑定）；
    * `bind_at` 段：` _ex=_g['_ex']` / ` _mt=_g['_mt']`（`_local_binds` 局部绑定）。

    bug 18 的直接特征就是这些行出现在 `def run` 之前（模块级）却带着 1 空格缩进。
    另外校验模块级行（`_RX0=`/`_SP=`/`_g=globals()`/`def _pyN(`）确实在 `def run` 之前，
    防止修偏成另一种错位。
    """
    lines = src.split("\n")
    def_lines = [i for i, line in enumerate(lines) if line.startswith("def run(")]
    assert len(def_lines) == 1, "产物里应恰好有一个 `def run(`：\n" + src
    def_at = def_lines[0]

    body_stmts = [(i, line) for i, line in enumerate(lines)
                  if _BODY_RE.match(line)]
    assert body_stmts, "产物里应至少有一条函数体注入语句：\n" + src
    for i, line in body_stmts:
        assert i > def_at, (
            "函数体注入语句落到了 `def run` 之前（就是 bug 18）：第 %d 行 %r，"
            "def run 在第 %d 行\n%s" % (i + 1, line, def_at + 1, src))
        indent = len(line) - len(line.lstrip(" "))
        assert indent == 1, (
            "函数体注入语句缩进应为 1 个空格（与 `def run` 的函数体一致），"
            "实际 %d：第 %d 行 %r\n%s" % (indent, i + 1, line, src))

    module_lines = [(i, line) for i, line in enumerate(lines)
                    if line.startswith(("_RX0=_rx(", "_SP=", "_g=globals()", "def _py"))]
    for i, line in module_lines:
        assert i < def_at, (
            "模块级行必须留在 `def run` 之前：第 %d 行 %r，def run 在第 %d 行\n%s"
            % (i + 1, line, def_at + 1, src))


# --------------------------------------------------------------------------- #
# 六种组合
# --------------------------------------------------------------------------- #
CASES = [
    # (名字, 字段, 期望结果)
    ("lookup_only", {"v": LOOK},
     [{"v": "Ada"}, {"v": "Bob"}]),
    ("match_only", {"m": RX},
     [{"m": HIT}, {"m": MISS}]),
    # bug 18 的最小复现：`_RX0` 与 `_SP=[...]` 都要插到 `def run` 之前
    ("match_lookup", {"m": RX, "v": LOOK},
     [{"m": HIT, "v": "Ada"}, {"m": MISS, "v": "Bob"}]),
    ("lookup_binding", {"v": LOOK, "z": BIND},
     [{"v": "Ada", "z": True}, {"v": "Bob", "z": True}]),
    ("match_binding", {"m": RX, "z": BIND},
     [{"m": HIT, "z": True}, {"m": MISS, "z": True}]),
    ("all_three", {"m": RX, "v": LOOK, "z": BIND},
     [{"m": HIT, "v": "Ada", "z": True}, {"m": MISS, "v": "Bob", "z": True}]),
]


@pytest.mark.parametrize("name,fields,expected", CASES,
                         ids=[c[0] for c in CASES])
def test_combo_compiles_and_runs(name, fields, expected):
    src = _gen(fields)

    # 1) 能编译（bug 18 时这里是 IndentationError）
    code = compile(src, "<insert_order>", "exec")

    # 2) 函数体语句没有掉到模块级
    _assert_no_module_level_body_statements(src)

    # 3) 运行结果精确相等
    ns = {}
    exec(code, ns)
    assert ns["run"](ROWS, tables=TABLES) == expected, src


def test_py_block_plus_lookup_compiles():
    """`late_blocks` 是第二处同源缺陷：`py{}` + `$lookup` 也曾产出同样的 IndentationError。"""
    src = _gen({"n": PY, "v": LOOK})
    _assert_no_module_level_body_statements(src)
    ns = _exec(src)
    assert ns["run"](ROWS, tables=TABLES) == [{"n": 1, "v": "Ada"},
                                              {"n": 2, "v": "Bob"}], src


def test_py_block_plus_regex_plus_lookup_compiles():
    """三段同现：`py{}`（late_blocks）+ `$match`（_rx_consts）+ `$lookup`（pro + `_SP`）。"""
    src = _gen({"n": PY, "m": RX, "v": LOOK})
    _assert_no_module_level_body_statements(src)
    ns = _exec(src)
    assert ns["run"](ROWS, tables=TABLES) == [
        {"n": 1, "m": HIT, "v": "Ada"},
        {"n": 2, "m": MISS, "v": "Bob"}], src


def test_generated_source_is_deterministic():
    """同一 schema 两次 `generate()` 逐字节相等（插入顺序修复不能引入随机性）。"""
    for _name, fields, _expected in CASES:
        assert _gen(fields) == _gen(fields)
    assert _gen({"n": PY, "m": RX, "v": LOOK}) == _gen({"n": PY, "m": RX, "v": LOOK})


def test_registry_fixed_lines_stay_before_def_run():
    """`_RX0=` / `_SP=` / `_g=globals()` 仍必须在 `def run` 之前（模块级）。

    平移规则的另一半：这几行如果被推到函数体内，`_T=` 会先于 `_SP` 定义执行。
    """
    src = _gen({"m": RX, "v": LOOK, "z": BIND})
    lines = src.split("\n")
    def_at = next(i for i, line in enumerate(lines) if line.startswith("def run("))
    for prefix in ("_RX0=_rx(", "_SP=", "_g=globals()"):
        hits = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        assert len(hits) == 1, "应有且只有一行 %r：\n%s" % (prefix, src)
        assert hits[0] < def_at, "%r 必须在 `def run` 之前（模块级）：\n%s" % (prefix, src)