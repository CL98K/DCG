"""打包契约：`pyproject.toml` 声明的包集合必须等于磁盘上真实的 `dcg` 子包集合。

背景：`[tool.setuptools] packages` 曾是一行硬编码白名单
（`packages = ["dcg", "dcg.jx", "dcg._accel"]`）。新增子包时漏改这一行**不会
有任何报错** —— `pip wheel` 照常成功，只是产物里静默少一个目录，装包的用户
`ImportError` 才会发现。这类缺陷在「装源码目录」的开发机上永远测不出来。

现在改成 `[tool.setuptools.packages.find]` + `include = ["dcg*"]`，白名单风险
从「漏写一行」变成「include/exclude 写错」。本文件守住两件事：

1. `find` 的匹配结果（用与 setuptools 相同的规则自己算，不引入新依赖）必须
   恰好等于磁盘上所有含 `__init__.py` 的 `dcg` 子包 —— 不多不少；
2. `exclude` 必须挡住 `build*`、`dist*`、`tests*` 这些不该进 wheel 的目录。
   注意 `find` 本身只递归进含 `__init__.py` 的目录，`build/lib/dcg`（Cython
   试验产物）**不会**被 `dcg*` 拾取 —— `exclude` 是防御性的，不是必需的；
   测试断言它确实被写下来了，避免有人「简化」成 `include = ["*"]`。
"""

from __future__ import annotations

import fnmatch
import io
import os
import re

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PYPROJECT = os.path.join(_ROOT, "pyproject.toml")
_MANIFEST = os.path.join(_ROOT, "MANIFEST.in")

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - 3.8 / 3.9 / 3.10
    tomllib = None


def _read_pyproject() -> dict:
    """读 `pyproject.toml` 的 `[tool.setuptools]` 段。

    3.11+ 用 `tomllib`；更老的解释器（本项目 `requires-python = ">=3.8"`，CI 里
    还有 3.8 的 abi3 job）没有 `tomllib`，退化成 `re` 只取本文件需要的两个键。
    """
    with io.open(_PYPROJECT, encoding="utf-8") as fh:
        text = fh.read()
    if tomllib is not None:
        return tomllib.loads(text)["tool"]["setuptools"]

    # 退化路径：只认 `include = [...]` / `exclude = [...]` 两种单行数组写法。
    out = {}
    for key in ("include", "exclude"):
        m = re.search(r"^\s*%s\s*=\s*\[(.*?)\]" % key, text, re.M | re.S)
        out[key] = re.findall(r'"([^"]*)"', m.group(1)) if m else []
    return {"packages": {"find": out}}


def _on_disk() -> list:
    """磁盘上真实的包名：`dcg` 下所有含 `__init__.py` 的目录（含 `dcg` 自身）。"""
    found = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(_ROOT, "dcg")):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        if "__init__.py" not in filenames:
            continue
        rel = os.path.relpath(dirpath, _ROOT).replace(os.sep, ".")
        found.append(rel)
    return sorted(found)


def _find_packages(include: list, exclude: list) -> list:
    """按 setuptools 的 `find_packages` 语义（前缀匹配 + 排除）算出打包结果。

    自己实现而不 `from setuptools import find_packages`：测试不该依赖构建后端
    在运行环境里可用，且这样连 `build/lib/dcg` 这种「磁盘上有、但不是源码包」
    的情形也能被如实算出来。
    """
    names = set()
    for dirpath, dirnames, filenames in os.walk(_ROOT):
        rel = os.path.relpath(dirpath, _ROOT).replace(os.sep, ".")
        depth = 0 if rel == "." else rel.count(".") + 1
        if depth > 8:  # 防御：不往很深的目录里钻
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        if rel == "." or "__init__.py" not in filenames:
            continue
        names.add(rel)
    picked = [
        n for n in names
        if any(n == p.rstrip("*") or n.startswith(p.rstrip("*")) for p in include)
    ]
    kept = [
        n for n in picked
        if not any(n == e.rstrip("*") or n.startswith(e.rstrip("*")) for e in exclude)
    ]
    return sorted(kept)


def test_packages_find_matches_disk():
    """`include`/`exclude` 算出来的包集合必须恰好等于磁盘上的 `dcg` 子包集合。"""
    cfg = _read_pyproject()["packages"]
    assert "find" in cfg, (
        "pyproject.toml 里没有 [tool.setuptools.packages.find]；"
        "硬编码 packages 白名单会静默漏包（见本文件模块 docstring）"
    )
    include = cfg["find"].get("include") or []
    exclude = cfg["find"].get("exclude") or []
    assert include, "[tool.setuptools.packages.find] 缺 include（`find` 会扫全仓库）"
    assert exclude, (
        "[tool.setuptools.packages.find] 缺 exclude；防御性排除被删掉了"
        "（`build*` / `dist*` / `tests*` 不该进 wheel）"
    )

    got = _find_packages(include, exclude)
    want = _on_disk()
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    assert not missing and not extra, (
        "打包结果与磁盘上的 dcg 子包不一致：\n  漏包（wheel 里会缺）: %s\n"
        "  多包（不该进 wheel）: %s\n  当前 include=%r exclude=%r"
        % (missing, extra, include, exclude)
    )


def test_accel_backend_is_packaged():
    """`dcg._accel` 必须真的在打包结果里 —— 否则双活退化成单活且不报错。"""
    cfg = _read_pyproject()["packages"]
    assert "find" in cfg, "pyproject.toml 里没有 [tool.setuptools.packages.find]"
    got = _find_packages(cfg["find"].get("include") or [],
                         cfg["find"].get("exclude") or [])
    assert "dcg._accel" in got, (
        "dcg._accel 没被打包：`dcg/runtime.py` 会静默退回纯 Python，"
        "而 `dcg/_accel/*.so` 与 `*.pyd` 仍随 wheel 发布，白占体积"
    )


def _raw_pyproject() -> str:
    """`pyproject.toml` 原文，供没有 `tomllib` 的解释器做文本级断言。"""
    with io.open(_PYPROJECT, encoding="utf-8") as fh:
        return fh.read()


def test_package_data_still_ships_binaries():
    """`package-data` 必须继续把预编译扩展带进 wheel。

    3.11+ 走 `tomllib` 的结构化读取；3.8/3.9/3.10 没有 `tomllib`，**改在原文上
    做文本断言**，而不是给 `_read_pyproject()` 的退化路径再补一个 `re` 解析器 ——
    `package-data` 是 TOML 嵌套表，用正则拼解析器等于维护一个迷你 TOML parser，
    下次加键还得改；而本用例要证明的事实只有一条：「有这个段、`dcg._accel` 在里
    面、模式覆盖 `*.so` 与 `*.pyd`」，原文断言足够，且两个分支证明的是同一件事。
    """
    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        text = _raw_pyproject()
        assert "[tool.setuptools.package-data]" in text, (
            "pyproject.toml 里没有 [tool.setuptools.package-data] 段"
        )
        section = text.split("[tool.setuptools.package-data]", 1)[1]
        # 只看到下一个表头为止，避免把别的段里的 `dcg._accel` 当成这里的。
        section = re.split(r"^\[", section, maxsplit=1, flags=re.M)[0]
        assert "dcg._accel" in section, (
            "[tool.setuptools.package-data] 缺 dcg._accel 条目"
        )
        assert '"*.so"' in section or "'*.so'" in section, (
            "package-data 的 dcg._accel 模式必须覆盖 *.so，实际段内容：%r" % (section,)
        )
        assert '"*.pyd"' in section or "'*.pyd'" in section, (
            "package-data 的 dcg._accel 模式必须覆盖 *.pyd，实际段内容：%r" % (section,)
        )
        return

    cfg = _read_pyproject()
    data = cfg.get("package-data") or {}
    assert "dcg._accel" in data, "[tool.setuptools.package-data] 缺 dcg._accel 条目"
    pats = data["dcg._accel"]
    assert any(p.endswith(".so") for p in pats) and any(p.endswith(".pyd") for p in pats), (
        "package-data 的 dcg._accel 模式必须同时覆盖 *.so 与 *.pyd，实际是 %r" % (pats,)
    )


# --------------------------------------------------------------- sdist 清单


def _manifest_rules():
    """把 `MANIFEST.in` 解析成 `[(命令, [参数, ...]), ...]`，**只扫非注释行**。

    注释必须排除：本文件与 `MANIFEST.in` 的注释里都写着 `*.py[cod]` 这几个字
    （用来警告它会把 `.pyd` 一起排掉）。若做全文 `in` 匹配，下面的反向断言会被
    自己的注释骗过 —— 所以先按行切词、跳过 `#` 开头的行，再只比对 token。
    """
    rules = []
    with io.open(_MANIFEST, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            rules.append((parts[0].lower(), parts[1:]))
    return rules


def _manifest_selects(rules, relpath, include_only=False):
    """按 distutils 的直觉模拟：include 类规则先收集，exclude 类规则后剔除。

    `recursive-include <dir> <pat>...` 只在 `<dir>/` 前缀内按 glob 匹配；
    `exclude` / `global-exclude` 按整个相对路径匹配。返回 True 表示该路径
    最终会进 sdist。`include_only=True` 时只看收集阶段（用于区分「压根没有
    收集规则」和「有规则但被 exclude 剔掉了」两种失败）。
    """
    selected = False
    for cmd, args in rules:
        if not args:
            continue
        if cmd == "include":
            if any(fnmatch.fnmatch(relpath, a) for a in args):
                selected = True
        elif cmd == "recursive-include":
            base = args[0].rstrip("/")
            if relpath.startswith(base + "/") and any(
                fnmatch.fnmatch(relpath, a) for a in args[1:]
            ):
                selected = True
    if include_only:
        return selected
    for cmd, args in rules:
        if not args:
            continue
        if cmd == "exclude":
            if any(fnmatch.fnmatch(relpath, a) for a in args):
                selected = False
        elif cmd == "recursive-exclude":
            base = args[0].rstrip("/")
            if relpath.startswith(base + "/") and any(
                fnmatch.fnmatch(relpath, a) for a in args[1:]
            ):
                selected = False
        elif cmd == "global-exclude":
            if any(fnmatch.fnmatch(relpath, a) for a in args):
                selected = False
    return selected


def test_manifest_in_covers_rust_rebuild_inputs():
    """`MANIFEST.in` 必须让 sdist 能重建 `dcg/_accel`：Rust 源 + Cargo.lock 都要在。

    背景：2.2.3 交付前 sdist 曾完全不含 `dcg/_accel` 的 Rust 源，从 sdist 无法
    重建 Rust 扩展；且清单里若写 `global-exclude *.py[cod]`，字符类会匹配 `.pyd`，
    把预编译二进制一起排掉（实测 sdist 里 `_accel.pyd` 消失）。两条都靠人肉发现，
    故在此固化。

    只读 `MANIFEST.in` 文本：不依赖 `dist/`（被 `.gitignore` 排除，CI 干净树里
    没有）、不 skip、不读二进制 —— 守的是**根因**（规则写错/写漏），不是产物。
    """
    assert os.path.isfile(_MANIFEST), (
        "仓库根缺 MANIFEST.in：sdist 会退回 setuptools 默认规则，"
        "`dcg/_accel` 的 Rust 源（*.rs / Cargo.toml / build.rs / Cargo.lock）"
        "一个都进不去，从 sdist 无法重建 Rust 扩展"
    )
    rules = _manifest_rules()
    assert rules, "MANIFEST.in 里没有任何有效规则（只有空行或注释）"

    # 1. 逐条要求：Rust 源、Cargo.lock、build.rs、预编译二进制都要有**收集**规则。
    #    只取 include 类命令的参数，避免把 `recursive-exclude ... *` 之类的通配
    #    误当成覆盖证据；比较用 basename，这样 `include dcg/_accel/Cargo.lock`
    #    也能满足 `Cargo.lock` 这一项。
    collected = []
    for cmd, args in rules:
        if cmd in ("include", "recursive-include"):
            collected.extend(os.path.basename(a) for a in args)
    for need, why in (
        ("*.rs", "Rust 源（`src/lib.rs` / `src/newfn.rs`）"),
        ("*.toml", "`dcg/_accel/Cargo.toml`"),
        ("build.rs", "`dcg/_accel/build.rs`"),
        ("Cargo.lock", "`dcg/_accel/Cargo.lock`（缺了就不是可重复构建）"),
        ("*.so", "Linux / macOS 预编译扩展"),
        ("*.pyd", "Windows 预编译扩展"),
    ):
        assert any(fnmatch.fnmatch(need, pat) for pat in collected), (
            "MANIFEST.in 没有收集 %s 的规则（需要 `%s`）：%s 不会进 sdist。"
            "当前收集到的模式：%r" % (why, need, need, sorted(set(collected)))
        )

    # 2. 反向断言：任何一条**非注释**规则都不得写成 `*.py[cod]` 这类字符类。
    charclass = []
    for _cmd, args in rules:
        for a in args:
            m = re.match(r"^\*\.py\[([^\]]*)\]$", a)
            if m and "d" in m.group(1):
                charclass.append(a)
    assert not charclass, (
        "MANIFEST.in 里出现了 %r：字符类 `[cod]` 会匹配 `d`，"
        "`_accel.pyd` 被当成字节码一起排掉，sdist 里的 Windows 二进制会消失"
        "（实测过：改成 `global-exclude *.pyc` + `*.pyo` 两行才恢复）"
        % (sorted(set(charclass)),)
    )

    # 3. 端到端模拟：真正需要的文件必须全部「被规则选中且没被 exclude 剔除」。
    needed = [
        "dcg/_accel/Cargo.toml",
        "dcg/_accel/Cargo.lock",
        "dcg/_accel/build.rs",
        "dcg/_accel/src/lib.rs",
        "dcg/_accel/src/newfn.rs",
        "dcg/_accel/_accel.pyd",
        "dcg/_accel/_accel.abi3.so",
        "dcg/_accel/_accel-macos-arm64.abi3.so",
        "dcg/_accel/_accel-macos-x64.abi3.so",
    ]
    dropped = [p for p in needed if not _manifest_selects(rules, p)]
    assert not dropped, (
        "这些文件按 MANIFEST.in 的规则**不会**进 sdist，从 sdist 就无法重建 "
        "Rust 扩展或会丢掉预编译二进制：%s\n"
        "（常见原因：缺 `recursive-include dcg/_accel *.rs *.toml build.rs`，"
        "或 `global-exclude *.py[cod]` 把 `*.pyd` 一起排掉了）" % dropped
    )


def test_manifest_in_ships_build_info_manifest():
    """`MANIFEST.in` 必须把 `dcg/_accel/BUILD_INFO.json` 收进 sdist。

    背景（实测）：v2.3.0 的 Release 附件 `dcg-2.3.0.tar.gz`（1486329 B / 92 个
    member）与 `DCG-2.3.0-src.zip`（1533541 B / 85 个 member）**都不含**这个文件。
    而 `build_accel.py --check` 是纯 Python 的同源核验入口（不需要 cargo），README
    §7.3 与 `验收报告.md` 的 D-ACCEL 段就是让从 sdist 解包的人跑它 —— 解包后缺清单，
    `--check` 必然打印「BUILD_INFO 缺失：…」并 exit 1。构建期不会有任何报错，只有
    使用者跑核验才会撞上，正是本文件开头说的那类「静默缺东西」缺陷。

    判据只取 `MANIFEST.in` 文本：**不读** `dist/` 里的 sdist 产物（`dist/` 被
    `.gitignore` 排除，CI 干净树里根本不存在，拿它当判据等于测试依赖本地残留），
    也不 skip / 不读二进制 —— 守的是规则本身，不是某一次构建的产物。
    """
    rules = _manifest_rules()
    relpath = "dcg/_accel/BUILD_INFO.json"

    assert _manifest_selects(rules, relpath, include_only=True), (
        "MANIFEST.in 里没有任何 include 类规则收集 %s：随 sdist 发布的 "
        "`build_accel.py --check` 会因缺清单直接 exit 1（v2.3.0 的 tar.gz 与 "
        "src.zip 实测都缺这个文件）。需要 `include dcg/_accel/BUILD_INFO.json`" % relpath
    )
    assert _manifest_selects(rules, relpath), (
        "%s 虽被收集规则选中，但被后面的 exclude 类规则剔掉了：解包 sdist 后 "
        "`build_accel.py --check` 仍会 exit 1。新规则必须落在所有 "
        "`global-exclude` / `recursive-exclude` 之前" % relpath
    )


# ------------------------------------------------------ PEP 621 项目元数据
#
# 下面 5 个用例守 `pyproject.toml` 的「元数据骨架」。这些键**没有任何构建期
# 校验**：漏写 `readme`、把 `dev` 依赖写成 PyPI 上不存在的发行名、把解释器区间
# 写错、`[project.urls]` 少一个键，`pip wheel` 全都照样 rc=0，只有装包的人在
# PyPI 项目页上才能发现 —— 正是本文件开头说的那类「静默缺东西」缺陷，故在此固化。
#
# 3.8 / 3.9 / 3.10 没有 `tomllib`，与 `test_package_data_still_ships_binaries()`
# 同策：分支里改做**原文**断言（`_raw_pyproject()`），证明的是同一件事，而不是
# 给本文件再养一个迷你 TOML parser。


def _project() -> dict:
    """`[project]` 表（结构化）。只在 `tomllib` 可用时调用。"""
    with io.open(_PYPROJECT, encoding="utf-8") as fh:
        return tomllib.loads(fh.read())["project"]


def _section_text(header: str) -> str:
    """取某个表头的原文段（到下一个 `[` 表头为止），**并丢掉整行注释**。

    注释必须丢：`[project]` 的 `classifiers` 数组里夹着带引号的例句注释，不丢会
    把这些注释当成数组元素读出来 —— 与 `_manifest_rules()` 跳过 `#` 行同源。
    """
    text = _raw_pyproject()
    assert ("\n" + header) in text, "pyproject.toml 里没有 %s 段" % header
    body = text.split("\n" + header, 1)[1]
    body = re.split(r"^\[", body, maxsplit=1, flags=re.M)[0]
    return "\n".join(ln for ln in body.splitlines() if not ln.strip().startswith("#"))


def _toml_string_array(section: str, key: str) -> list:
    """从原文段里读 `<key> = [ ... ]` 的字符串元素（多行数组也认）。"""
    m = re.search(r"^\s*%s\s*=\s*\[(.*?)\n\]" % key, section, re.M | re.S)
    assert m, "pyproject.toml 里没有 `%s = [...]` 数组（原文段：%r）" % (key, section)
    return re.findall(r'"([^"]*)"', m.group(1))


def test_dev_extra_names_the_real_distribution():
    """`dev` extra 必须写 `jsonata-python>=0.7`，不能写 PyPI 上不存在的 `jsonata>=0.7`。

    背景（实测，不是推测）：PyPI 上 `jsonata` 这个发行名只发到 0.2.5，且那是另一个
    与本项目无关的极简求值器；真正提供 0.7+ 的发行名是 `jsonata-python`，其顶层
    import 名仍然是 `jsonata`（所以测试里的 `import jsonata` 不用改）。此前 `dev`
    写成 `jsonata>=0.7`，后果是 `pip install -e .[dev]` / `pip install .[dev]`
    **一律 rc=1**：`ERROR: Could not find a version that satisfies the requirement
    jsonata>=0.7; extra == "dev" (from versions: 0.2.0, 0.2.1, 0.2.2, 0.2.3, 0.2.4,
    0.2.5)`。而 CI 一直绕开 `[dev]` 直接 `pip install pytest jsonata-python`，所以
    这个错从没被任何一条流水线触发过 —— 没人报错，不代表没问题。
    """
    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        section = _section_text("[project.optional-dependencies]")
        assert '"jsonata-python>=0.7"' in section, (
            "dev extra 必须声明 \"jsonata-python>=0.7\"（真正的发行名，"
            "import 名仍是 jsonata）；当前段内容：%r" % (section,)
        )
        assert not re.search(r'"jsonata\s*[><=!~]', section), (
            "dev extra 里出现了裸 `jsonata>=...` 规格：PyPI 上该发行名只到 0.2.5，"
            "`pip install .[dev]` 会 rc=1。当前段内容：%r" % (section,)
        )
        return

    dev = _project()["optional-dependencies"]["dev"]
    assert "jsonata-python>=0.7" in dev, (
        "dev extra 必须声明 \"jsonata-python>=0.7\"：PyPI 上 `jsonata` 只到 0.2.5，"
        "`jsonata>=0.7` 根本不存在，`pip install .[dev]` 会 rc=1；实际 dev=%r"
        % (dev,)
    )
    wrong = [r for r in dev if re.match(r"jsonata\s*[><=!~]", r)]
    assert not wrong, (
        "dev extra 里的 %r 指向错误的发行名（`jsonata` 只发到 0.2.5，且是另一个包）："
        "要写 `jsonata-python>=0.7`，它安装的顶层模块名仍然是 `jsonata`" % (wrong,)
    )


def test_license_uses_the_old_style_text_form():
    """许可证三件套：老式 `license = { text = ... }` + Apache classifier + `license-files`。

    为什么**不用** PEP 639 的 SPDX 字符串 `license = \"Apache-2.0\"`（那样会产出
    `License-Expression:`）：字符串形态要求 setuptools>=77，而 setuptools>=76 自己的
    `Requires-Python` 就是 `>=3.9`。本项目声明 `requires-python = ">=3.8"`，且
    ci.yml 的 py3.8 腿真的在跑 `pip install -e .`（build isolation 会解析到
    75.3.0，实测直接 `ValueError: invalid pyproject.toml config: 'project.license'`
    + `ERROR Backend subprocess exited`）。为一个只在项目页展示的字段打红 3.8 的
    源码安装路径不划算 —— 这个取舍是有意的，本用例把它钉住，防止有人「顺手
    升级成 SPDX」，也防止有人把配套的 license classifier 当成冗余删掉。
    """
    # 1. 文件事实：`license-files` 指向的目标必须真实存在且确实是 Apache-2.0 全文。
    path = os.path.join(_ROOT, "LICENSE")
    assert os.path.isfile(path), (
        "仓库根缺 LICENSE：`license = { text = ... }` 只在元数据里声明许可证，"
        "sdist / wheel 里拿不到全文，`License-File:` 也不会出现在 METADATA"
    )
    with io.open(path, encoding="utf-8") as fh:
        head = fh.read(200)
    assert "Apache License" in head and "Version 2.0" in head, (
        "LICENSE 不是 Apache-2.0 全文（开头 200 字节里找不到 "
        "\"Apache License\" / \"Version 2.0\"）：与 `license` 声明不符"
    )

    # 2. 元数据事实。
    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        project_text = _section_text("[project]")
        assert re.search(
            r'^\s*license\s*=\s*\{\s*text\s*=\s*"Apache-2\.0"\s*\}',
            project_text, re.M,
        ), (
            "`project.license` 必须是老式表 `{ text = \"Apache-2.0\" }`"
            "（SPDX 字符串形态要 setuptools>=77，会把 3.8 的源码安装打红）；"
            "当前 [project] 段：%r" % (project_text,)
        )
        assert "License :: OSI Approved :: Apache Software License" in project_text, (
            "缺 `License :: OSI Approved :: Apache Software License` classifier："
            "它是老式 `License:` 的配套写法（与 license 表达式冲突只在字符串形态下"
            "才发生），少了它 PyPI 的许可证筛选不命中"
        )
        assert 'license-files = ["LICENSE"]' in _section_text("[tool.setuptools]"), (
            "`[tool.setuptools] license-files` 必须显式列出 LICENSE："
            "默认通配 `LICEN[CS]E*` 会随 setuptools 版本变化，不能当契约"
        )
        return

    project = _project()
    lic = project.get("license")
    assert isinstance(lic, dict) and lic.get("text") == "Apache-2.0", (
        "`project.license` 必须是老式表 `{ text = \"Apache-2.0\" }`，不能是 SPDX "
        "字符串（字符串形态要 setuptools>=77，而 setuptools>=76 要求 Python>=3.9，"
        "会让 ci.yml 的 py3.8 腿 `pip install -e .` 直接 ValueError）；实际是 %r"
        % (lic,)
    )
    assert "License :: OSI Approved :: Apache Software License" in project["classifiers"], (
        "缺 `License :: OSI Approved :: Apache Software License` classifier："
        "老式 `License:` 的配套写法，少了它 PyPI 许可证筛选不命中"
    )
    license_files = _read_pyproject().get("license-files")
    assert license_files == ["LICENSE"], (
        "`[tool.setuptools] license-files` 必须显式是 [\"LICENSE\"]"
        "（不依赖构建后端随版本变化的默认通配）；实际是 %r" % (license_files,)
    )


def test_classifiers_match_the_supported_python_range():
    """classifiers 的 Python 区间必须与 `requires-python` 和 trove 列表都自洽。

    三条具体约束（都是踩过/能踩的坑）：

    1. 下界从 `requires-python` 推出来，必须**同时**列 `Python :: 3` 与 `3.8` …
       `3.13`：只列子版本时 PyPI 的「Python 3」筛选不会命中；
    2. **不列 3.14 / 3.15**：ci.yml 的矩阵确实在测它们，但 trove classifiers 里
       还没有这两个值，写上去只会在上传时被校验丢弃 —— 版本覆盖归 CI，classifier
       只承诺「已正式发布且声明支持」的版本；
    3. **不写 `Typing :: Typed`**：仓库里没有 `py.typed`，写了等于承诺「装完就有
       类型信息」，实际 mypy 会报 `import-untyped`。
    """
    # 上界：当前已正式发布、且本项目声明支持的最高版本是 3.13。
    ceil_minor = 13

    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        section = _section_text("[project]")
        m = re.search(r'^\s*requires-python\s*=\s*"([^"]*)"', section, re.M)
        assert m, "[project] 缺 requires-python"
        requires_python = m.group(1)
        classifiers = _toml_string_array(section, "classifiers")
    else:
        project = _project()
        requires_python = project["requires-python"]
        classifiers = list(project["classifiers"])

    m = re.match(r"^>=\s*(\d+)\.(\d+)$", requires_python)
    assert m, (
        "`requires-python` 必须是 `>=X.Y` 形式（本用例靠它推 classifiers 的下界）："
        "实际是 %r" % (requires_python,)
    )
    floor_major, floor_minor = int(m.group(1)), int(m.group(2))
    assert floor_major == 3, (
        "`requires-python` 下界不是 Python 3（%r）：classifiers 与本用例都按 3.x 写"
        % (requires_python,)
    )

    assert "Programming Language :: Python :: 3" in classifiers, (
        "缺 `Programming Language :: Python :: 3`：PyPI 的「Python 3」筛选靠它，"
        "只列 3.8–3.13 的子版本时该筛选完全不命中。当前：%r" % (classifiers,)
    )
    got = [
        c.rsplit("::", 1)[1].strip()
        for c in classifiers
        if re.match(r"^Programming Language :: Python :: \d+\.\d+$", c)
    ]
    want = ["3.%d" % i for i in range(floor_minor, ceil_minor + 1)]
    # 按次版本号排，不能用字典序："3.10" 的字典序小于 "3.8"。
    got.sort(key=lambda s: int(s.split(".", 1)[1]))
    assert got == want, (
        "classifiers 列的 Python 版本（%r）必须恰好等于 `requires-python` 下界到 "
        "3.%d 的区间 %r：漏列会让用户以为不支持，多列（尤其 3.14/3.15）会在上传时"
        "被 trove 校验丢弃" % (got, ceil_minor, want)
    )
    assert len(classifiers) == len(set(classifiers)), (
        "classifiers 有重复条目，trove 校验会丢弃重复项：%r"
        % (sorted({c for c in classifiers if classifiers.count(c) > 1}),)
    )
    assert "Typing :: Typed" not in classifiers, (
        "写了 `Typing :: Typed` 但仓库里没有 `py.typed`（见下一个断言）："
        "这等于承诺「装完就有类型信息」，mypy 实际会报 import-untyped"
    )
    assert not os.path.isfile(os.path.join(_ROOT, "dcg", "py.typed")), (
        "`dcg/py.typed` 突然出现了：那就该同步加 `Typing :: Typed` classifier "
        "并删掉上面两条断言（两者必须一起变，否则元数据在骗人）"
    )


def test_core_metadata_is_declared():
    """`readme` / `authors` / `keywords` / `name` / `version` 五项必须齐备。

    `readme` 缺了 → wheel 的 METADATA 没有 `Description-Content-Type`，PyPI 项目页
    只剩一行 description（本项目 README 有 8 万多字节，全白写）；`authors` /
    `keywords` 缺了 → 项目页作者区、标签区空白。`name` / `version` 是既有契约，
    这里只防「重构元数据时被顺手改名 / 改版本」（逐字一致性由
    `tests/test_docs_consistency.py` 守 `dcg.__version__`）。
    """
    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        section = _section_text("[project]")
        assert re.search(r'^\s*name\s*=\s*"dcg"\s*$', section, re.M), (
            "`project.name` 不是 \"dcg\"：[project] 段：%r" % (section,)
        )
        assert re.search(r'^\s*version\s*=\s*"\d+\.\d+\.\d+"', section, re.M), (
            "`project.version` 缺失或不是 X.Y.Z：[project] 段：%r" % (section,)
        )
        assert re.search(r'^\s*readme\s*=\s*"README\.md"\s*$', section, re.M), (
            "`project.readme` 必须指向 README.md：缺了 METADATA 就没有 "
            "Description-Content-Type，PyPI 项目页没有长描述"
        )
        assert re.search(r"^\s*authors\s*=\s*\[\s*\{\s*name\s*=", section, re.M), (
            "`project.authors` 缺了或写成了空数组"
        )
        assert re.search(r"^\s*keywords\s*=\s*\[", section, re.M), (
            "`project.keywords` 缺了：PyPI 项目页的标签区会空白"
        )
        return

    project = _project()
    assert project.get("name") == "dcg", (
        "`project.name` 被改成了 %r：包名是对外契约（import 名与发行名都得是 dcg）"
        % (project.get("name"),)
    )
    assert re.match(r"^\d+\.\d+\.\d+$", project.get("version") or ""), (
        "`project.version` 缺失或不是 X.Y.Z：实际 %r" % (project.get("version"),)
    )
    assert project.get("readme") == "README.md", (
        "`project.readme` 必须是 \"README.md\"：缺了 wheel 的 METADATA 就没有 "
        "Description-Content-Type，PyPI 项目页只剩一行 description；实际 %r"
        % (project.get("readme"),)
    )
    assert os.path.isfile(os.path.join(_ROOT, "README.md")), (
        "`project.readme` 指向的 README.md 不存在：构建期会直接失败"
    )

    authors = project.get("authors")
    assert isinstance(authors, list) and authors, (
        "`project.authors` 必须是非空数组（PyPI 项目页的作者区靠它）；实际 %r"
        % (authors,)
    )
    assert all(a.get("name") for a in authors if isinstance(a, dict)), (
        "`project.authors` 每项都要有 name（不写 email 可以，名字不能空）：%r"
        % (authors,)
    )

    keywords = project.get("keywords")
    assert isinstance(keywords, list) and keywords, (
        "`project.keywords` 必须是非空数组（PyPI 项目页的标签区靠它）；实际 %r"
        % (keywords,)
    )
    bad = [k for k in keywords if not re.match(r"^[a-z0-9][a-z0-9._-]*$", k)]
    assert not bad, (
        "keywords 必须是纯小写、无空格的标记 %r：PyPI 的标签区分词、含空格或大写"
        "会让标签被切碎或去重" % (bad,)
    )
    assert len(keywords) == len(set(keywords)), (
        "keywords 有重复项：%r" % (keywords,)
    )
    assert "jsonata" in keywords, (
        "keywords 里没有 \"jsonata\"：这个包的核心就是把 JSONata 编译成 Python，"
        "少了它按语义搜索基本搜不到。当前：%r" % (keywords,)
    )


def test_project_urls_are_declared():
    """`[project.urls]` 的 Homepage / Repository / Issues / Changelog 四个键都要有。

    这是 PyPI 项目页左侧那四个链接（METADATA 里的 `Project-URL:`）。缺 Homepage
    或 Repository → 项目页没有回仓库的入口；缺 Changelog → 用户找不到变更记录
    （本项目没有独立 CHANGELOG 文件，约定指向 GitHub Releases 页）。
    """
    want = {
        "Homepage": "https://github.com/CL98K/DCG",
        "Repository": "https://github.com/CL98K/DCG",
        "Issues": "https://github.com/CL98K/DCG/issues",
        "Changelog": "https://github.com/CL98K/DCG/releases",
    }

    if tomllib is None:  # pragma: no cover - 3.8 / 3.9 / 3.10
        section = _section_text("[project.urls]")
        urls = dict(re.findall(r'^(\w+)\s*=\s*"([^"]*)"', section, re.M))
    else:
        urls = dict(_project().get("urls") or {})
    assert urls, "pyproject.toml 里没有 [project.urls] 段（或它是空的）"

    missing = sorted(set(want) - set(urls))
    assert not missing, (
        "`[project.urls]` 缺 %r：PyPI 项目页左侧对应链接为空。当前有 %r"
        % (missing, sorted(urls))
    )
    wrong = {k: urls[k] for k in want if urls[k] != want[k]}
    assert not wrong, (
        "`[project.urls]` 与约定的仓库地址不一致：%r（期望 %r）——"
        "链接写错时 PyPI 页上点进去是 404，构建期不会有任何提示"
        % (wrong, {k: want[k] for k in wrong})
    )
    insecure = {k: v for k, v in urls.items() if not v.startswith("https://")}
    assert not insecure, (
        "`[project.urls]` 里有非 https 的链接：%r（PyPI 侧栏会拒绝/降级显示）"
        % (insecure,)
    )
