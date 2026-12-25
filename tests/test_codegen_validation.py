# -*- coding: utf-8 -*-
"""Stateless code-generation validation helpers."""
from dcg import codegen_validation as validation


def test_qualname_importable_resolves_module_level_objects():
    ok, why = validation.qualname_importable("dcg.runtime.UNDEF")
    assert (ok, why) == (True, "")


def test_qualname_importable_rejects_local_or_missing_objects():
    ok, why = validation.qualname_importable("sample.<locals>.function")
    assert not ok and "局部作用域" in why
    ok, why = validation.qualname_importable("dcg.runtime.does_not_exist")
    assert not ok and why
