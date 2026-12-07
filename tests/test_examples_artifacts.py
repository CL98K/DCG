# -*- coding: utf-8 -*-
"""`examples/flight_generated_*.py` / `.pyx` 的守护：入库产物必须与当前生成器逐字节相同。

## 为什么要专门一个文件

这 4 个文件是**文档里引用的产物样例**（README 与架构 都指着它们说
「这就是 dcg 生成的东西」），但**没有任何测试读它们**，于是 codegen 换了三版产物
形态之后它们仍是旧样子（`_o.append([...])` 直接调用、`.pyx` 缺 `cdef object _d`）。

之所以长期没人发现：它们既不在 `tests/` 的输入里，也不带 `# dcg: <schema>`
标记，`tests/test_doc_products.py` 的重生成比对完全够不到。

## 钉住的三件事

1. **逐字节等于重新生成的结果**（形状变体 = 同一 schema 换 `output.shape`）。
2. **`.pyx` 与 `.py` 的差值只有 cdef 块**（`tests/codegen_rules.py` 的规则 9）。
3. **它们仍然能被 import 并跑出正确结果**（防止「字节对但语义死掉」）。

本文件**不**重新定义飞行 schema —— 直接读 `examples/flight.json`，与文档同源。
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os

import pytest

import dcg
from codegen_rules import rule9_cython_same_semantics

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EX = os.path.join(_ROOT, "examples")
_SCHEMA_PATH = os.path.join(_EX, "flight.json")


def _read(path: str) -> str:
    with io.open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _schema() -> dict:
    with io.open(_SCHEMA_PATH, encoding="utf-8", newline="") as f:
        return json.load(f)


def _shaped(shape: str) -> dict:
    s = copy.deepcopy(_schema())
    s["output"]["shape"] = shape
    return s


_SHAPES = ("list", "dict", "index")


# -- 1. 逐字节 ---------------------------------------------------------------
@pytest.mark.parametrize("shape", _SHAPES)
def test_generated_py_matches_current_generator(shape):
    """`examples/flight_generated_<shape>.py` == `dcg.generate(同 schema, shape=X)`。"""
    path = os.path.join(_EX, "flight_generated_%s.py" % shape)
    assert os.path.exists(path), "样例产物缺失：%s" % path
    got = _read(path)
    want = dcg.generate(_shaped(shape))
    assert got == want, (
        "examples/flight_generated_%s.py 与当前生成器输出不一致；"
        "改了 codegen 就要重新生成这 4 个样例：\n--- 文件 ---\n%s\n--- 当前 ---\n%s"
        % (shape, got, want))


def test_generated_pyx_matches_current_generator():
    """`examples/flight_generated_cython.pyx` == `dcg.generate(schema, cython=True)`。"""
    path = os.path.join(_EX, "flight_generated_cython.pyx")
    assert os.path.exists(path), "样例产物缺失：%s" % path
    assert _read(path) == dcg.generate(_schema(), cython=True), (
        "examples/flight_generated_cython.pyx 与当前生成器输出不一致")


def test_pyx_differs_from_py_only_by_cdef_block():
    """规则 9：`.pyx` 剥掉 cdef 块后必须与 `.py` 逐字节相同。"""
    py = _read(os.path.join(_EX, "flight_generated_list.py"))
    pyx = _read(os.path.join(_EX, "flight_generated_cython.pyx"))
    ok, msg, bad = rule9_cython_same_semantics(py, pyx)
    assert ok, "规则 9 违规：%s（%s）" % (bad, msg)


# -- 2. 形状语义 ------------------------------------------------------------
def test_shapes_differ_only_in_return_statement():
    """三种形状的「加工」必须一致，差异只许出现在返回形态上。

    `list` / `index` 走行容器：剥掉 `return` 行后必须逐行相同。
    `dict` 在**非直出列数**达到 `dcg.codegen._COLUMN_APPEND_MIN`、且没有开启 TRACE、
    没有不能整层直出的 aggregate 时会走「列直写」档（每列一个 list、每行一次
    `append`，省掉每行的临时 list 与整批转置）。2.6.1 起判据不再要求「字段间存在
    裸名互引」——`_refs` 只决定 `_columns_from_source` 是否放弃无行容器快路径，
    与「该不该列直写」无关。走这条档时源码差异合法地扩大到
    「列初始化 + append 包装 + return」三处，
    因此判据落到语义：dict 的每一列必须与 list 形状的对应列逐值相同。
    """
    lst = _read(os.path.join(_EX, "flight_generated_list.py")).splitlines()
    idx = _read(os.path.join(_EX, "flight_generated_index.py")).splitlines()
    body = [ln for ln in lst if not ln.lstrip().startswith("return")]
    assert [ln for ln in idx if not ln.lstrip().startswith("return")] == body, (
        "list 与 index 的加工逻辑应当完全一致，只有 return 形态不同")

    mod_lst = _load_module(os.path.join(_EX, "flight_generated_list.py"))
    mod_dict = _load_module(os.path.join(_EX, "flight_generated_dict.py"))
    rows = _rows()
    out_lst = mod_lst.run(rows)
    out_dict = mod_dict.run(rows)
    with io.open(_SCHEMA_PATH, encoding="utf-8", newline="") as f:
        keys = list(json.load(f)["out"]["fields"])
    assert list(out_dict) == keys, "dict 形状应按 schema 字段顺序返回全部列"
    assert out_dict == {k: [r[i] for r in out_lst] for i, k in enumerate(keys)}, (
        "dict 形状的列必须与 list 形状的对应列逐值相同（换形状不改加工）")


# -- 3. 可执行 --------------------------------------------------------------
def _load_module(path: str):
    spec = importlib.util.spec_from_file_location("_fl_example", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _rows():
    with io.open(os.path.join(_EX, "flight_rows.json"), encoding="utf-8",
                 newline="") as f:
        return json.load(f)


def test_generated_py_is_runnable():
    """样例产物能 import 并跑出 9 列（用与文档同源的 `examples/flight_rows.json`）。"""
    mod = _load_module(os.path.join(_EX, "flight_generated_list.py"))
    rows = _rows()
    out = mod.run(rows)
    assert isinstance(out, list)
    assert len(out) == len(rows["index"])
    assert all(len(r) == 9 for r in out), "每行应有 9 列"


def test_generated_dict_shape_returns_columns():
    """`dict` 形状：返回 9 个具名列，每列长度等于行数（列式直出）。"""
    mod = _load_module(os.path.join(_EX, "flight_generated_dict.py"))
    out = mod.run(_rows())
    assert set(out) == {"hour", "hourA", "hourB", "hourC", "hourD",
                        "hourE", "hourF", "hourG", "hourH"}
    n = len(_rows()["index"])
    assert all(len(v) == n for v in out.values())


def test_generated_index_shape_returns_keyed_rows():
    """`index` 形状：返回 `{0: row0, 1: row1, ...}`，行内容与 list 形状一致。"""
    mod_idx = _load_module(os.path.join(_EX, "flight_generated_index.py"))
    mod_lst = _load_module(os.path.join(_EX, "flight_generated_list.py"))
    rows = _rows()
    got = mod_idx.run(rows)
    assert list(got) == list(range(len(rows["index"])))
    assert list(got.values()) == mod_lst.run(rows)
