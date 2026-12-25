"""三档 `mode`（raw/debug/release）的产物级回归。

## 这个文件守什么

三个 mode 之间的差别是**产物源码**，所以每条都要
「形态断言」+「结果等价断言」两半：只看结果，改动被回退时测试仍然绿；只看
形态，形态改了但算错也发现不了。

三件必须钉死的事：

1. **debug 是默认态**。用同一 schema 以默认参数和 `mode="debug"` 生成两遍，
   字节必须完全一致。
2. **开启态去掉调试绑定**。默认态产物有 `_g=globals()` 和每行若干
   ` _x=_g['_x']` 局部绑定（`dcg/codegen.py` 的 `_local_binds`），这是
   「可调试」形态的唯一可见标志；开启态必须一个都不剩。这里配了负控：
   同一断言在默认态必须为假，否则断言是空的。
3. **不越界内联**。`$sum/$average/$max/$min` 走 `_ACC`（Rust 加速，≥24
   元素时生效），`$trim` 因 `_WS_RE` 不在 `runtime.__all__` 而无法内联，
   `$exists`/`$not(字段)` 的证明不足 —— 这些在开启态**仍必须是 helper 调用**。
   丢掉它们不是「更彻底的内联」，是把语义和加速一起丢了。

## 证据链的一部分

`$string` 的内联只在实参**可证为整数**时成立：`str(2.0)` 给 `'2.0'` 而
`_S(2.0)` 给 `'2'`，两者不等价。这条既有缺陷（默认模式也存在）在本轮一并
修复，`TestStringOnlyIntInlines` 用「int 出 `str(`、float 出 `_S(`」钉住它，
并断言两态在 float 上结果相同。
"""
from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dcg  # noqa: E402
from dcg import codegen as cg  # noqa: E402
from dcg import runtime as rt  # noqa: E402


def _schema(fields, shape="list", name="ia"):
    return {
        "name": name,
        "input": {"source": "$"},
        "output": {"shape": shape},
        "out": {"type": "object", "fields": fields},
    }


def _run(src, data):
    ns = {}
    exec(compile(src, "<gen/ia.py>", "exec"), ns)
    return ns["run"](data)


#: 覆盖「已内联」「保留 helper」「需要声明类型才能内联」三类算子的最小 schema。
FIELDS = {
    "name": {"type": "str", "value": "$.name"},
    "v": {"type": "int64", "value": "$.v"},
    "f": {"type": "float64", "value": "$.f"},
    "xs": {"type": "list", "value": "$.xs"},
    "up": {"type": "str", "expr": "$uppercase($.name)"},
    "lo": {"type": "str", "expr": "$lowercase($.name)"},
    "ln": {"type": "int64", "expr": "$length($.name)"},
    "ab": {"type": "int64", "expr": "$abs($.v)"},
    "sm": {"type": "int64", "expr": "$sum($.xs)"},
    "av": {"type": "float64", "expr": "$average($.xs)"},
    "mx": {"type": "int64", "expr": "$max($.xs)"},
    "mn": {"type": "int64", "expr": "$min($.xs)"},
    "tm": {"type": "str", "expr": "$trim($.name)"},
    "ex": {"type": "bool", "expr": "$exists($.name)"},
    "stf": {"type": "str", "expr": "$string($.f)"},
    "sti": {"type": "str", "expr": "$string($.v)"},
}

#: 三行全部**符合声明类型**（开启态以「输入符合 schema」为前提，见 README §7.4）。
ROWS = [
    {"name": "  Ab  ", "v": 3, "f": 2.0, "xs": [1, 2, 3]},
    {"name": "xy", "v": 0, "f": 1 / 3, "xs": [4]},
    {"name": "q", "v": -7, "f": 0.1 + 0.2, "xs": [2, 5]},
]


def _gen(mode="debug"):
    return dcg.generate(_schema(FIELDS), mode=mode)


class TestGenerationModes:
    """三档 mode 契约：raw 保守、debug 默认、release 优化。"""

    def test_default_is_debug_and_release_is_distinct_mode(self):
        sch = _schema(FIELDS)
        assert dcg.generate(sch) == dcg.generate(sch, mode="debug")
        assert dcg.generate(sch, mode="release") != dcg.generate(sch, mode="debug")

    def test_raw_preserves_helpers_while_debug_inlines_safe_calls(self):
        sch = _schema({
            "name": {"type": "str", "value": "$.name"},
            "ln": {"type": "int64", "expr": "$length($.name)"},
        })
        raw = dcg.generate(sch, mode="raw")
        debug = dcg.generate(sch, mode="debug")
        assert "_g=globals()" in raw
        assert "_ln(_name)" in raw
        assert "len(_name)" not in raw
        assert "len(_name)" in debug

        rows = [{"name": "Ada"}, {"name": "李"}]
        assert _run(raw, rows) == _run(debug, rows)

    def test_raw_keeps_operator_helpers_and_disables_cross_field_sharing(self):
        sch = _schema({
            "a": {"type": "int64", "value": "$.a"},
            "b": {"type": "int64", "expr": "$.a + 1"},
            "c": {"type": "int64", "expr": "$.a + 1"},
        }, shape="rows")
        raw = dcg.generate(sch, mode="raw")
        debug = dcg.generate(sch, mode="debug")

        assert "_ad(" in raw
        assert "(_f0:=" not in raw
        assert "_f0" not in raw
        assert "_ad(" not in debug
        assert _run(raw, [{"a": 2}]) == _run(debug, [{"a": 2}])

    def test_raw_does_not_fold_constant_arithmetic(self):
        sch = _schema({"v": {"type": "int64", "expr": "1 + 2"}})
        raw = dcg.generate(sch, mode="raw")
        debug = dcg.generate(sch, mode="debug")
        assert "_ad(1,2)" in raw
        assert "_ad(1,2)" not in debug
        assert _run(raw, [{}]) == _run(debug, [{}])

    @pytest.mark.parametrize("bad", ["", "fast", "RAW", None])
    def test_unknown_mode_rejected(self, bad):
        with pytest.raises(ValueError, match="mode must be"):
            dcg.generate({"not": "a schema"}, mode=bad)
        with pytest.raises(ValueError, match="mode must be"):
            cg.build({"not": "a schema"}, ".", mode=bad)

    def test_cli_mode_selects_manifest_mode(self, tmp_path, capsys):
        schema_path = tmp_path / "mode.json"
        schema_path.write_text(json.dumps(_schema(FIELDS)), encoding="utf-8")
        out = tmp_path / "out"
        assert cg._main([str(schema_path), "-o", str(out), "--mode", "raw"]) == 0
        capsys.readouterr()
        with open(out / "gen" / "ia.manifest.json", encoding="utf-8") as f:
            assert json.load(f)["mode"] == "raw"


# --------------------------------------------------------------------------
# 1. 默认态逐字节不变
# --------------------------------------------------------------------------


class TestDefaultDebugIsByteIdentical:
    def test_default_equals_explicit_false(self):
        """默认 mode=debug；不传与显式 mode=debug 必须字节相同。"""
        s = _schema(FIELDS)
        assert dcg.generate(s) == dcg.generate(s, mode="debug")

    def test_off_and_on_differ(self):
        """负控的一半：两态源码不同（否则下面所有形态断言都不成立）。"""
        assert _gen("debug") != _gen("release")

    def test_off_is_the_documented_debug_form(self):
        """默认态必须仍是「可调试」形态：有 `_g=globals()` 与逐行绑定。"""
        off = _gen("debug")
        assert "_g=globals()" in off
        assert "=_g['" in off


# --------------------------------------------------------------------------
# 2. 开启态去掉调试绑定（含负控）
# --------------------------------------------------------------------------


class TestNoDebugBindsWhenOn:
    def test_no_globals_alias(self):
        on = _gen("release")
        assert "_g=globals()" not in on
        assert "_g[" not in on

    def test_no_per_name_binds(self):
        on = _gen("release")
        assert "=_g['" not in on
        # helper 仍被直接按名调用，说明删的是「别名」不是「调用」。
        assert "_sm(_xs)" in on or "_sm(" in on

    def test_negative_control_same_assertions_hold_in_off(self):
        """负控：把同一批断言套到默认态上必须为假 —— 证明它们不是恒真。"""
        off = _gen("debug")
        assert "_g=globals()" in off
        assert "=_g['" in off


# --------------------------------------------------------------------------
# 2a. mode 与 `inline_optional` 正交
# --------------------------------------------------------------------------


class TestInlineSwitchesAreOrthogonal:
    def test_release_keeps_is_u_guard_when_optional_inlining_is_disabled(self):
        """release 形态不应偷偷把 `inline_optional=False` 改回 True。"""
        sch = _schema({
            "opt": {"type": "str", "value": "$.opt", "optional": True},
            "up": {"type": "str", "expr": "$uppercase($.opt)"},
        })
        src = dcg.generate(sch, mode="release", inline_optional=False)
        guard_lines = [line for line in src.splitlines() if "None if" in line]

        # release 形态去掉调试绑定；守卫形式则由
        # `inline_optional` 独立决定，不能因为 release 而改成 `is _U`。
        assert "_g=globals()" not in src
        assert any("is_u(" in line for line in guard_lines)
        assert not any(" is _U else " in line for line in guard_lines)

        # 形态不同但在合规输入上仍应得到同一结果。
        row = [{"opt": "Ada"}]
        assert _run(src, row) == _run(
            dcg.generate(sch, mode="release", inline_optional=True), row
        )


# --------------------------------------------------------------------------
# 3. 可证算子被内联
# --------------------------------------------------------------------------


class TestOperatorsInlined:
    def test_uppercase_lowercase(self):
        on = _gen("release")
        assert "_name.upper()" in on
        assert "_name.lower()" in on
        assert "_up(" not in on

    def test_length_and_abs(self):
        on = _gen("release")
        assert "len(_name)" in on
        assert "abs(_v)" in on
        assert "_ln(" not in on
        assert "_ab(" not in on

    def test_off_still_calls_helpers_on_undeclared_optional(self):
        """两态真正的分界点是 **optional** 字段（声明类型本身已足以内联）。

        `name` 声明了 `str`，默认态也会发 `_name.upper()`；只有「可选 + 无
        default」这类证不出来的字段，默认态才退回 helper，而 release
        按声明类型信任它。这条用例钉住这个差异，避免有人把开关理解成
        「无条件把所有算子都展开」。
        """
        sch = _schema({
            "opt": {"type": "str", "value": "$.opt", "optional": True},
            "up": {"type": "str", "expr": "$uppercase($.opt)"},
        })
        off = dcg.generate(sch)
        on = dcg.generate(sch, mode="release")
        assert "_up(_opt)" in off
        assert "_opt.upper()" in on
        assert "_up(_opt)" not in on


# --------------------------------------------------------------------------
# 4. 不越界：`_ACC` 族与不可证算子仍是 helper
# --------------------------------------------------------------------------


class TestHelpersArePreserved:
    @pytest.mark.parametrize("pat,why", [
        ("_sm(_xs)", "$sum 走 _ACC（≥24 元素加速），不得绕过"),
        ("_av(_xs)", "$average 走 _ACC，不得绕过"),
        ("_mx(_xs)", "$max 走 _ACC，不得绕过"),
        ("_mn(_xs)", "$min 走 _ACC，不得绕过"),
        ("_tm(_name)", "$trim 依赖 _WS_RE，该名不在 runtime.__all__"),
        ("_ex(_name)", "$exists 无内联规则"),
    ])
    def test_helper_kept(self, pat, why):
        on = _gen("release")
        assert pat in on, f"{pat} 在完全内联态被丢掉了：{why}"

    def test_helper_alias_lines_are_what_we_removed(self):
        """删的是 ` _sm=_g['_sm']` 这类别名行，不是 helper 调用本身。"""
        off = _gen("debug")
        assert " _sm=_g['_sm']" in off
        assert " _sm=_g['_sm']" not in _gen("release")


# --------------------------------------------------------------------------
# 5. 两态运行结果逐值等价（合规输入）
# --------------------------------------------------------------------------


class TestRuntimeEquivalence:
    def test_results_identical_on_compliant_rows(self):
        off, on = _gen("debug"), _gen("release")
        got_off, got_on = _run(off, ROWS), _run(on, ROWS)
        assert got_on == got_off
        # 再钉一次「结果确实算出来了」，避免两边都空/都 None 也算相等。
        assert [r[0] for r in got_on] == ["  Ab  ", "xy", "q"]
        assert got_on[0][8] == 6  # $sum([1,2,3])
        assert got_on[0][9] == 2.0  # $average([1,2,3])

    def test_float_string_representation_matches(self):
        """`$string(float)` 两态都给 `_S` 口径（`2.0` → `'2'`）。"""
        got_on = _run(_gen("release"), ROWS)
        got_off = _run(_gen("debug"), ROWS)
        assert got_on[0][-2] == got_off[0][-2] == "2"
        assert got_on[1][-2] == "0.333333333333333"

    def test_int_string_still_plain_str(self):
        got_on = _run(_gen("release"), ROWS)
        assert got_on[0][-1] == "3"
        assert got_on[2][-1] == "-7"


# --------------------------------------------------------------------------
# 6. 「信任 schema 声明」的代价：不合规输入抛原生异常
# --------------------------------------------------------------------------


class TestSchemaTrustCost:
    def test_missing_optional_raises_in_on(self):
        """开启态不再为缺失值兜底 —— 这是设计取舍，不是 bug。"""
        sch = _schema({
            "opt": {"type": "str", "value": "$.opt", "optional": True},
            "up": {"type": "str", "expr": "$uppercase($.opt)"},
        })
        row = [{}]  # `opt` 缺失 → `_U`
        off = _run(dcg.generate(sch), row)
        # 默认态：`_up(_U)` 走 EAFP，返回 undefined（导出时落成 `_U`）。
        assert off[0][0] is None
        assert rt.is_u(off[0][1])
        with pytest.raises(AttributeError):
            _run(dcg.generate(sch, mode="release"), row)

    def test_non_numeric_raises_in_on(self):
        """`abs` 对 `_U` / `None` 在默认态返回 undefined，开启态直接抛。"""
        sch = _schema({
            "v": {"type": "int64", "value": "$.v", "optional": True},
            "ab": {"type": "int64", "expr": "$abs($.v)"},
        })
        row = [{}]
        off = _run(dcg.generate(sch), row)
        assert rt.is_u(off[0][1])
        with pytest.raises(TypeError):
            _run(dcg.generate(sch, mode="release"), row)


# --------------------------------------------------------------------------
# 7. `build()` 落盘：manifest 自证来源
# --------------------------------------------------------------------------


class TestBuildManifest:
    #: 必须含可选字段 —— 只声明 `str` 的必填字段在**默认态**就已经内联成
    #: `_name.upper()`，两态产物会完全相同，sha256 比不出东西来。
    BUILD_FIELDS = {
        "name": {"type": "str", "value": "$.name"},
        "opt": {"type": "str", "value": "$.opt", "optional": True},
        "up": {"type": "str", "expr": "$uppercase($.opt)"},
    }

    def test_manifest_records_mode_and_artifact_differs(self, tmp_path):
        sch = _schema(self.BUILD_FIELDS)
        off_m = dcg.build(sch, str(tmp_path / "off"), name="ia_off")
        on_m = dcg.build(sch, str(tmp_path / "on"), name="ia_on", mode="release")
        assert off_m["mode"] == "debug"
        assert on_m["mode"] == "release"
        # 同一 schema 的两态产物必须不同，且 sha256 也不同 —— 否则 manifest
        # 里的自证字段毫无意义。
        assert off_m["artifact_sha256"] != on_m["artifact_sha256"]
        assert off_m["lines"] > on_m["lines"]  # 去掉绑定行后更短

    def test_manifest_json_on_disk_matches(self, tmp_path):
        sch = _schema(self.BUILD_FIELDS)
        m = dcg.build(sch, str(tmp_path), name="ia_disk", mode="release")
        path = os.path.join(str(tmp_path), "gen", "ia_disk.manifest.json")
        with open(path, "r", encoding="utf-8") as f:
            disk = json.load(f)
        assert disk["mode"] == "release"
        assert disk["artifact"] == m["artifact"]
        assert disk["artifact_sha256"] == m["artifact_sha256"]
        # 落盘产物本身必须是开启态（无 `_g=globals()`），别只信 manifest。
        with open(m["artifact"], "r", encoding="utf-8") as f:
            assert "_g=globals()" not in f.read()

    @pytest.mark.parametrize("mode", ["raw", "debug", "release"])
    def test_manifest_records_mode_and_shape(self, tmp_path, mode):
        sch = _schema(self.BUILD_FIELDS)
        m = dcg.build(sch, str(tmp_path), name="mode_" + mode, mode=mode)
        assert m["mode"] == mode
        with open(m["artifact"], "r", encoding="utf-8") as f:
            src = f.read()
        if mode == "release":
            assert "_g=globals()" not in src
        else:
            assert "_g=globals()" in src

    @pytest.mark.parametrize("mode", ["raw", "debug", "release"])
    def test_runtime_traceback_points_to_generated_file_and_line(self, tmp_path, mode):
        """All modes keep ordinary Python runtime traceback locations on disk."""
        sch = _schema({
            "value": {"type": "any", "expr": "py{ return int($.value) }"},
        })
        manifest = dcg.build(sch, str(tmp_path / mode), name="trace_" + mode,
                             mode=mode)
        artifact = manifest["artifact"]
        ns = {}
        with open(artifact, "r", encoding="utf-8") as f:
            exec(compile(f.read(), artifact, "exec"), ns)

        with pytest.raises(ValueError) as caught:
            ns["run"]([{"value": "not-an-int"}])

        frames = caught.value.__traceback__
        while frames is not None:
            frame = frames.tb_frame
            if frame.f_code.co_filename == artifact:
                assert frames.tb_lineno > 0
                break
            frames = frames.tb_next
        else:
            pytest.fail("runtime traceback did not include generated artifact path")


# --------------------------------------------------------------------------
# 8. `$string` 只在可证整数时内联（既有缺陷修复的守护）
# --------------------------------------------------------------------------


class TestStringOnlyIntInlines:
    def test_semantic_basis(self):
        """断言的依据：`str` 与 `_S` 在 float/bool/容器上都不等价。"""
        assert rt._S(2.0) == "2" and str(2.0) == "2.0"
        assert rt._S(1e-7) == "1e-7" and str(1e-7) == "1e-07"
        assert rt._S(True) == "true" and str(True) == "True"
        assert rt._S([1, 2]) == "[1,2]" and str([1, 2]) == "[1, 2]"
        # int 上两者相同 —— 这正是唯一允许内联的情形。
        assert rt._S(7) == str(7) == "7"

    def test_int_field_emits_str(self):
        on = _gen("release")
        assert "str(_v)" in on

    def test_float_field_emits_helper(self):
        on = _gen("release")
        assert "_S(_f)" in on
        assert "str(_f)" not in on

    def test_boolean_arg_falls_back(self):
        sch = _schema({"flag": {"type": "bool", "value": "$.flag"},
                       "st": {"type": "str", "expr": "$string($.flag)"}})
        on = dcg.generate(sch, mode="release")
        assert "_S(" in on and "str(" not in on.split("def run(")[1]
