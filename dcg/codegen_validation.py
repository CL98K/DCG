# -*- coding: utf-8 -*-
"""Build-time schema validation helpers without a codegen dependency."""
from __future__ import annotations

import importlib

from .schema import SchemaError


def qualname_importable(q: str) -> tuple[bool, str]:
    """Check whether a qualified name can be resolved like runtime dispatch."""
    if not q:
        return False, "qualname 为空"
    if "<locals>" in q or "<lambda>" in q or "<listcomp>" in q:
        return False, f"qualname 不可导入（局部作用域/匿名函数）：{q}"
    s = q.rfind(".")
    first_err = ""
    while s > 0:
        try:
            mod = importlib.import_module(q[:s])
        except Exception as e:  # noqa: BLE001 - report import failure to caller
            if not first_err:
                first_err = f"{type(e).__name__}: {e}"
            s = q.rfind(".", 0, s)
            continue
        obj = mod
        try:
            for part in q[s + 1:].split("."):
                obj = getattr(obj, part)
        except AttributeError as e:
            return False, f"属性链不可取（{e}）；模块 {q[:s]!r} 里没有 {q[s + 1:]!r}"
        return True, ""
    return False, (f"没有可取的前缀能 import 成模块（最后一次错误：{first_err}）；"
                   "产物在运行期也无法解析，注册对象必须模块级可导入")


def check_reserved(schema: dict, reserved) -> None:
    """Reject output fields that shadow generated-code names."""
    for fname in schema["out"]["fields"]:
        if fname in reserved or fname.startswith("_"):
            raise SchemaError(
                f"out.fields.{fname}",
                f"字段名 {fname!r} 与生成码内部名冲突（保留名/前缀 _）；请改名")


def check_aggregate_shape(norm: dict) -> None:
    """Require aggregate fields to use the column-oriented dict shape."""
    shape = norm["output"]["shape"]
    if shape == "dict":
        return

    def walk(fields: dict, prefix: str) -> None:
        """Reject aggregates at any depth under a non-dict output shape."""
        for fname, spec in fields.items():
            path = f"{prefix}.{fname}"
            if spec.get("aggregate"):
                raise SchemaError(
                    path,
                    f'"aggregate" 只在 output.shape 为 "dict" 时生效（它把该 '
                    f'object 字段拆成子键「列」，行式容器没有列的位置），当前 '
                    f'output.shape 是 "{shape}"；要聚合请把 output.shape 改成 '
                    f'"dict"，或删掉该字段的 "aggregate"')
            sub = spec.get("fields")
            if sub:
                walk(sub, path + ".fields")

    walk(norm["out"]["fields"], "out.fields")


def check_rfunc_importable(quals, qualname_check) -> None:
    """Reject registered callables that generated runtime dispatch cannot import."""
    bad = []
    for q in quals:
        ok, why = qualname_check(q)
        if not ok:
            bad.append(f"$ 函数 {q!r} 在产物运行期无法导入：{why}")
    if bad:
        raise SchemaError(
            "out.fields", "；".join(bad) +
            "。修复：把注册对象定义在**模块级**（不要用 lambda / 闭包 / 局部函数），"
            "或放在可 import 的模块里再注册")
