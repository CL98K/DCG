"""Regression tests for build's staged multi-artifact publication."""

import os
import sys
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import dcg
import dcg.codegen as codegen



def _schema(*, trace=True, value="$.v"):
    return {
        "name": "atomicity",
        "output": {"shape": "list", "trace": trace},
        "out": {"type": "object", "fields": {"v": {"type": "any", "value": value}}},
    }


def _artifact_bytes(root):
    gen = Path(root) / "gen"
    names = ["atomicity.py", "atomicity.trace.py", "atomicity.manifest.json"]
    return {name: (gen / name).read_bytes() for name in names}


def test_trace_generation_failure_leaves_existing_artifacts_unchanged(build_dir, monkeypatch):
    dcg.build(_schema(), build_dir)
    before = _artifact_bytes(build_dir)

    original = codegen._generate_norm
    calls = 0

    def fail_trace(norm, *args, **kwargs):
        nonlocal calls
        calls += 1
        if kwargs.get("trace"):
            raise RuntimeError("trace generation failed")
        return original(norm, *args, **kwargs)

    monkeypatch.setattr(codegen, "_generate_norm", fail_trace)
    with pytest.raises(RuntimeError, match="trace generation failed"):
        dcg.build(_schema(value="$.changed"), build_dir, overwrite=True)

    assert calls == 2
    assert _artifact_bytes(build_dir) == before


def test_replace_failure_restores_already_published_files(build_dir, monkeypatch):
    dcg.build(_schema(), build_dir)
    before = _artifact_bytes(build_dir)
    original_replace = codegen.os.replace
    calls = 0

    def fail_second_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated publish failure")
        return original_replace(src, dst)

    monkeypatch.setattr(codegen.os, "replace", fail_second_replace)
    with pytest.raises(OSError, match="simulated publish failure"):
        dcg.build(_schema(value="$.changed"), build_dir, overwrite=True)

    assert calls == 3  # failed publish + rollback of the first artifact + cleanup
    assert _artifact_bytes(build_dir) == before
    assert not list((Path(build_dir) / "gen").glob(".*.tmp"))
    assert not list((Path(build_dir) / "gen").glob(".*.bak"))


def test_staging_write_failure_leaves_existing_artifacts_unchanged(build_dir, monkeypatch):
    dcg.build(_schema(), build_dir)
    before = _artifact_bytes(build_dir)
    original_fdopen = codegen.os.fdopen
    writes = 0

    def fail_second_write(fd, *args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 2:
            os.close(fd)
            raise OSError("simulated staging write failure")
        return original_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(codegen.os, "fdopen", fail_second_write)
    with pytest.raises(OSError, match="simulated staging write failure"):
        dcg.build(_schema(value="$.changed"), build_dir, overwrite=True)

    assert writes == 2
    assert _artifact_bytes(build_dir) == before
    assert not list((Path(build_dir) / "gen").glob(".*.tmp"))
    assert not list((Path(build_dir) / "gen").glob(".*.bak"))
