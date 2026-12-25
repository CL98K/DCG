"""同步契约：改代码后，「哪些文件必须跟着改」由测试强制，不靠人记。

背景：「还有 README 中的信息，是不是也需要同步更新？性能，生成代码啥的，
这些工作不用我提醒吧？该的啥，那些受影响，相关文件内容是否要同步更新，这些事应该是
流程性的」。

这条要求的本质是：**同步不是一次性动作，而是一条可执行的规则**。所以这里把「谁引用了
谁」写成断言 —— 任意一处改了而另一处没改，pytest 立刻红，并指名该改哪里。

已有的三份守护各管一摊，不重复：
* `tests/test_docs_consistency.py` —— 硬数字（helper 数、函数并集、门禁数、语料数）。
* `tests/test_doc_products.py` —— 产物代码块必须等于真实 `dcg.generate` 输出。
* `tests/test_doc_error_messages.py` —— 文档里的报错文案必须等于真实异常文本。

本文件补的是它们没管的三类**跨文件一致性**：
1. **测试计数**：`README.md` 的两处、`验收报告.md` 的三处必须等于真实收集数；
2. **性能数字**：文档里引用的比值必须能在 `evidence/perf_protocol.json` 找到同一个数；
3. **结果文件边界**：`验收报告.md` 不得承载逐轮的工作区 / 未跟踪文件清单。
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_README = os.path.join(_ROOT, "README.md")
_REPORT = os.path.join(_ROOT, "验收报告.md")
_PROTOCOL = os.path.join(_ROOT, "evidence", "perf_protocol.json")
_ARCH = os.path.join(_ROOT, "DCG 整体设计方案与架构文档.md")

#: 已登记的「环境性跳过」用例 —— 唯一允许出现在「收集数 - passed」差额里的东西。
#:
#: 这里原来是一个魔数区间 `_SKIP_RANGE = range(8, 10)`。区间只约束**条数**，不约束
#: **谁**被跳过：任何一条新写的 skip、或某个环境把某条既有用例整体跳过，都能落在
#: 区间里蒙混过关（把 10 改成 11 只是把另一处环境差异钉死，不是守护）。现在改成
#: 显式登记表，两个方向都钉住：
#:
#: * 条数：登记表在当前环境下算出的条数（见 ``_expected_skips()``）必须出现在报告
#:   按环境分叉记录的「收集数 - passed」台账里 —— 反过来，报告里也不许出现登记表
#:   解释不了的差额。单一数字只可能对某一种环境成立（是否装了可选依赖 `jsonata`、
#:   工作树是否干净、根下有没有状态区文件，各差一两条），所以报告要逐环境各记一行；
#: * 身份：登记表里的每个 nodeid 必须真的出现在 `--collect-only` 输出里 —— 用例被
#:   删掉或改名后登记表会腐烂，等于豁免了一个不存在的用例。
#:
#: ``_ALWAYS_SKIPPED`` 与机器无关；其余按当前环境由 ``_expected_skips()`` 挑用。
_ALWAYS_SKIPPED = (
    # `tests/test_codegen_snapshot.py` 的 4 条非确定 helper 对拍：结果不可复现
    "tests/test_codegen_snapshot.py::TestHelperBehaviourParity::"
    "test_fragment_matches_callable[_nw]",
    "tests/test_codegen_snapshot.py::TestHelperBehaviourParity::"
    "test_fragment_matches_callable[_ms]",
    "tests/test_codegen_snapshot.py::TestHelperBehaviourParity::"
    "test_fragment_matches_callable[_rn]",
    "tests/test_codegen_snapshot.py::TestHelperBehaviourParity::"
    "test_fragment_matches_callable[_sh]",
)

#: 没装 `jsonata` 时（CI 不装 `[dev]` extra）官方实现交叉核对那一条跳过。
_NO_JSONATA_SKIPPED = (
    "tests/test_jx_conformance.py::test_cross_check_against_official_jsonata",
)

#: 工作区干净（没有未跟踪证据文件）时，负向守护那一条自己跳过。
_CLEAN_TREE_SKIPPED = (
    "tests/test_sync_contract.py::test_report_has_no_per_round_workspace_inventory",
)

#: 项目根没有本会话状态区文件时，两条状态区断言跳过。
_NO_STATE_FILE_SKIPPED = (
    "tests/test_sync_contract.py::test_progress_md_has_objective",
    "tests/test_sync_contract.py::test_progress_md_has_runtime_state_fields",
)

#: 所有**可能**被算进差额的用例（登记表全集，用于校验登记表没腐烂）。
_ALL_REGISTERED_SKIPS = (
    _ALWAYS_SKIPPED
    + _NO_JSONATA_SKIPPED
    + _CLEAN_TREE_SKIPPED
    + _NO_STATE_FILE_SKIPPED
)


def _read(path: str) -> str:
    with io.open(path, encoding="utf-8") as fh:
        return fh.read()


#: `--collect-only` 原始输出的一次性缓存：计数与 nodeid 校验共用同一次子进程。
_COLLECT_OUTPUT: list = []


def _collect_output() -> str:
    """`--collect-only` 的原始 stdout（进程内缓存，只起一次 pytest 子进程）。"""
    if _COLLECT_OUTPUT:
        return _COLLECT_OUTPUT[0]
    # 子进程必须与这里的 `encoding="utf-8"` 对齐：`tests/conftest.py` 的
    # `pytest_terminal_summary` 会打中文 `SANDBOX_REASON`，Windows 上子进程默认按
    # GBK 写 stdout，父进程按 utf-8 解码会在词中间撞上 0xcf 之类的字节
    # （`UnicodeDecodeError: 'utf-8' codec can't decode byte 0xcf in position 109291`），
    # 读取线程挂掉后 `stdout` 变成 None，测试报一个与被测行为无关的 TypeError。
    # 用 PYTHONUTF8=1 而不是 `-X utf8`：环境变量会传给子进程里的所有进程。
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only",
         "-p", "no:cacheprovider", os.path.join(_ROOT, "tests")],
        capture_output=True, text=True, encoding="utf-8", cwd=_ROOT, env=env,
    ).stdout
    # 注意别加 `-q`：conftest 的 `pytest_terminal_summary` 会先打一行 COUNT_SUMMARY，
    # `-q` 下就看不到汇总行、也拿不到逐条 nodeid 了。
    _COLLECT_OUTPUT.append(out)
    return out


def _collect_counts() -> int:
    """真实收集数：`--collect-only` 汇总行里的 collected 总数。"""
    out = _collect_output()
    # 汇总行形如 "1146 tests collected in 0.36s"
    m = re.search(r"(\d+)\s+tests?\s+collected", out)
    assert m, "无法从 collect-only 输出解析收集总数：\n" + out[-800:]
    return int(m.group(1))


def _collect_nodeids() -> set:
    """`--collect-only` 输出的全部 nodeid（含参数化后缀），用于校验登记表未腐烂。"""
    out = _collect_output()
    ids = {line.strip() for line in out.splitlines()
           if line.strip().startswith("tests/") and "::" in line}
    assert ids, "无法从 collect-only 输出解析 nodeid：\n" + out[-800:]
    return ids


def _tree_has_no_untracked_evidence() -> bool:
    """与 ``test_report_has_no_per_round_workspace_inventory`` 同一判定口径。

    ``True`` 表示那条测试此刻**会自行跳过**（工作区干净，或根本没有可用的 git）。
    """
    try:
        untracked = _git_untracked()
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - 无 git 环境
        return True
    return not [p for p in untracked
                if not _is_generated_artifact(p) and not _is_runtime_state(p)]


def _expected_skips() -> tuple:
    """当前环境**应当**出现的确切跳过用例（nodeid 元组）。

    恒定项与机器无关；其余三项按环境挑用，判定口径与那些测试里的 ``pytest.skip``
    一一对应 —— 谁会被跳过，就在这里点名。
    """
    expected = list(_ALWAYS_SKIPPED)
    if importlib.util.find_spec("jsonata") is None:
        expected += list(_NO_JSONATA_SKIPPED)
    if _tree_has_no_untracked_evidence():
        expected += list(_CLEAN_TREE_SKIPPED)
    if _progress_path() is None:
        expected += list(_NO_STATE_FILE_SKIPPED)
    return tuple(expected)


def _registered_skip_counts() -> set:
    """登记表在**所有**环境下能算出的跳过条数（必然项 + 三个开关的幂集，至多 8 个）。

    报告是「按环境分叉的台账」：每个环境记的差额都必须等于 ``len(_expected_skips())``
    的某个可能取值，而不是某个写死的数字。这个集合就是「台账允许出现的差额」。
    """
    counts = {len(_ALWAYS_SKIPPED)}
    for group in (_NO_JSONATA_SKIPPED, _CLEAN_TREE_SKIPPED, _NO_STATE_FILE_SKIPPED):
        counts |= {n + len(group) for n in counts}
    return counts


#: 由工具 `生成` 的中间产物，不是证据、不该登记进 `验收报告.md`。
#:
#: 为什么需要这一条：CI（`.github/workflows/ci.yml`）里跑 `pip install -e .`
#: 会在仓库根生成 `dcg.egg-info/`，pytest 步骤又把输出重定向到 `pytest.log`；
#: 这两样在工作区里表现为"未跟踪文件"，断言会把它们当漏登记的证据报红，
#: 于是**每个版本、每一次 CI 都必然失败**（真机上不存在，所以本机测不出来）。
#: 判定成"产物"而不是"证据"的依据：删掉它们不影响任何结论，且 `.gitignore`
#: 之外再生成一次即可复现。
_ARTIFACT_PREFIXES = ("_tmp/", "build/", "dist/")
_ARTIFACT_DIR_SUFFIX = ".egg-info"
_ARTIFACT_NAMES = ("pytest.log",)


def _is_generated_artifact(path: str) -> bool:
    """该未跟踪路径是否属于工具生成的中间产物（不参与证据清单断言）。"""
    if path.startswith(_ARTIFACT_PREFIXES):
        return True
    parts = path.split("/")
    if any(part.endswith(_ARTIFACT_DIR_SUFFIX) for part in parts[:-1]):
        return True
    if parts[0].endswith(_ARTIFACT_DIR_SUFFIX):
        return True
    return len(parts) == 1 and parts[0] in _ARTIFACT_NAMES


#: 项目根目录下的**运行时状态**文件，不是交付物、不进证据清单。
#:
#: `AGENTS.md` §7「状态持久化」把 `PROGRESS.md` / `PROGRESS_LOG.md` 定义为
#: 「只放项目根目录」的运行时状态（task / step / lead_poll_at / poll_count 等），
#: 由 Lead 每轮覆盖写入，随会话变化而变化。它们的内容是**某一时刻的调度状态**，
#: 不是任何结论的证据 —— 删掉不影响任何验收结论，重新跑一次会话即可再生成，
#: 与 `_ARTIFACT_NAMES` 里的 `pytest.log` 同类。
#:
#: 为什么不登记进 `验收报告.md`：登记等于把「每轮都会变的调度快照」写进交付文档，
#: 报告会随轮询不断过期，而它并不承载任何可验收的结论。所以这里按「非交付物」
#: 排除，而不是把它塞进报告的工作区清单。
#:
#: `AGENTS.md` §7 起改为「状态区按会话隔离」：状态文件名带会话标识
#: （`{session_id}_PROGRESS.md` / `{session_id}_PROGRESS_LOG.md`），平台不提供
#: 会话标识时才退化为 `PROGRESS.md` / `PROGRESS_LOG.md`。因此这里认**两代命名**：
#: 一是两个退化名，二是任何以 `_PROGRESS.md` / `_PROGRESS_LOG.md` 结尾的名字。
#: 只认前者的话，会话隔离后新形态的状态文件会被当成未跟踪证据报红。
_RUNTIME_STATE_NAMES = ("PROGRESS.md", "PROGRESS_LOG.md")
_RUNTIME_STATE_SUFFIXES = ("_PROGRESS.md", "_PROGRESS_LOG.md")


def _is_runtime_state(path: str) -> bool:
    """该未跟踪路径是否属于 AGENTS.md §7 的根目录运行时状态文件。"""
    if "/" in path:
        return False  # 只认项目根一级，子目录里的同名文件不算状态区
    return path in _RUNTIME_STATE_NAMES or path.endswith(_RUNTIME_STATE_SUFFIXES)


def _git_untracked() -> list:
    """`git status` 的未跟踪文件，路径已归一成正斜杠、无引号转义。"""
    out = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain",
         "--untracked-files=all"],
        capture_output=True, text=True, encoding="utf-8", cwd=_ROOT,
    ).stdout
    paths = []
    for line in out.splitlines():
        if not line.startswith("??"):
            continue
        path = line[3:].strip().strip('"')
        paths.append(path.replace("\\", "/"))
    return paths


# --------------------------------------------------------------------------- #
# 1. 测试计数：文档自述必须等于真实收集数
# --------------------------------------------------------------------------- #

def test_docs_other_than_report_have_no_test_counts():
    """测试通过/失败/收集数只允许出现在 `验收报告.md` 里。

    其余文档（、JSONata）是给用户看的规格与手册，写死
    「N passed / M failed」这类某一次运行的结果，一改测试就过期，而且会把
    「测试跑没跑过」混进「能力是什么」里。计数唯一权威是。
    """
    docs = [
        _README,
        os.path.join(_ROOT, "DCG 接口实现细节文档.md"),
        os.path.join(_ROOT, "DCG 整体设计方案与架构文档.md"),
        os.path.join(_ROOT, "JSONata 语法.md"),
    ]
    bad = []
    for path in docs:
        text = _read(path)
        for pat in (r"\d+\s+tests（", r"passed\s*/\s*\d+\s*failed", r"\d+\s+collected"):
            m = re.search(pat, text)
            if m:
                bad.append("%s 命中 %r" % (os.path.basename(path), m.group(0)))
    assert not bad, "除验收报告外，文档里不允许出现测试计数：%s" % bad


def test_report_test_count_matches_collection():
    """`验收报告.md` 是测试计数的唯一出处，且必须与真实收集数一致。

    「收集数 - passed」的差额只允许由 ``_expected_skips()`` 点名的环境性跳过构成。
    不同环境（是否装了可选依赖 ``jsonata``、工作树是否干净、根下有没有状态区文件）
    的差额本来就不同，所以判据不是某个写死的数字，而是**当前环境下登记表算出的
    条数**：它必须出现在报告按环境分叉记录的台账里；报告里也不许出现登记表算不出
    来的差额。登记表本身用 `--collect-only` 的 nodeid 反查，避免它腐烂成一个豁免
    不存在用例的空转名单。
    """
    total = _collect_counts()
    report = _read(_REPORT)

    pairs, colle = set(), set()
    for line in report.splitlines():
        # 演进对照行取「→」右侧的最新值
        cur = line.split("→")[-1] if "→" in line else line
        for a, b in re.findall(r"(\d+)\s+passed\s*/\s*(\d+)\s+failed", cur):
            pairs.add((int(a), int(b)))
        colle |= {int(x) for x in re.findall(r"(\d+)\s+collected", cur)}

    assert pairs, "验收报告里找不到「N passed / F failed」形态的计数"
    assert colle, "验收报告里找不到「N collected」形态的计数"

    bad_c = {c for c in colle if c != total}
    assert not bad_c, "验收报告里的 collected 数 %s 与真实收集数 %d 不一致" % (sorted(bad_c), total)

    bad_f = {p for p in pairs if p[1] != 0}
    assert not bad_f, "验收报告宣称有失败 %s，但验收要求全绿" % sorted(bad_f)

    # 登记表不许腐烂：点名的用例必须真实存在（否则等于豁免了一个不存在的用例）。
    ids = _collect_nodeids()
    unregistered = sorted(set(_ALL_REGISTERED_SKIPS) - ids)
    assert not unregistered, (
        "跳过登记表里的用例在 `--collect-only` 输出里不存在（被删/改名了？）：%s"
        % unregistered
    )

    expected = _expected_skips()
    documented = {total - passed for passed, _failed in pairs}
    explainable = _registered_skip_counts()
    assert len(expected) in documented, (
        "当前环境按登记表应跳过 %d 条：%s。但 `验收报告.md` 里没有任何一条"
        "「收集数(%d) - passed」等于 %d（现有 %s）。报告是**按环境分叉的台账**："
        "可选依赖 jsonata、工作树是否干净、根下有无状态区文件各自差一两条，必须"
        "逐环境各记一行计数。新写的 skip 要先登记进 `_ALWAYS_SKIPPED` / 对应的"
        "条件登记表，再在报告里补同环境的计数"
        % (len(expected), list(expected), total, len(expected), sorted(documented))
    )
    assert documented <= explainable, (
        "`验收报告.md` 里出现了登记表解释不了的跳过条数 %s（登记表在任意环境下只能"
        "算出 %s）；差额必须**全部**是已登记的环境性跳过"
        % (sorted(documented - explainable), sorted(explainable))
    )


def test_report_test_file_table_sum_matches_collection():
    """`验收报告.md` 的逐文件收集表必须与实际 `tests/test_*.py` 一致。

    这张表曾长期「各行之和 ≠ 合计」：漏列一个文件、另一个文件数字过期，合计行却是
    对的，于是没有守护时谁也不会发现。这里做两件事：

    * 行集合必须等于磁盘上的 `tests/test_*.py` 集合（不许多、不许少）；
    * 各行 collected 之和必须等于真实收集总数（与 ``_collect_counts`` 同一口径）。

    下一层的「passed / skipped 之和 == collected」由
    ``test_report_test_count_matches_collection`` 负责，两条互补。
    """
    total = _collect_counts()
    report = _read(_REPORT).splitlines()
    start = next((i for i, l in enumerate(report) if l.startswith("### 3.1 ")), -1)
    assert start >= 0, "验收报告里找不到 §3.1 测试文件表（标题被改名了？）"
    end = next(
        (i for i in range(start + 1, len(report))
         if report[i].startswith(("## ", "### "))),
        len(report),
    )

    rows = {}
    for line in report[start:end]:
        # 单元格可能是 `244`、**200**、*65* 三种写法（侧重项用粗体强调）。
        m = re.match(
            r"\|\s*`?(tests/[\w./-]+\.py)`?\s*\|\s*[*_]*\s*(\d+)\s*[*_]*\s*\|",
            line.strip(),
        )
        if m:
            rows[m.group(1).split("/")[-1]] = int(m.group(2))
    assert rows, "§3.1 表格里没有解析到任何 `tests/*.py` 行（表结构变了？）"

    tests_dir = os.path.join(_ROOT, "tests")
    actual = sorted(
        name for name in os.listdir(tests_dir)
        if name.startswith("test_") and name.endswith(".py")
    )
    listed = sorted(rows)
    missing = sorted(set(actual) - set(listed))
    extra = sorted(set(listed) - set(actual))
    assert not missing and not extra, (
        "§3.1 的测试文件表与磁盘不一致：\n  漏列: %s\n  多列: %s"
        % (missing, extra)
    )

    # 同一份 collect-only 输出同时提供逐文件的真实计数；不要只校验行和，
    # 否则两个文件互相错位时合计仍可能恰好相等。
    collected_by_file = Counter(
        os.path.basename(nodeid.split("::", 1)[0])
        for nodeid in _collect_nodeids()
        if nodeid.split("::", 1)[0].startswith("tests/test_")
        and nodeid.split("::", 1)[0].endswith(".py")
    )
    mismatch = {
        name: {"report": rows.get(name), "collected": collected_by_file.get(name, 0)}
        for name in sorted(set(rows) | set(collected_by_file))
        if rows.get(name) != collected_by_file.get(name, 0)
    }
    assert not mismatch, (
        "§3.1 逐文件 collected 与 collect-only nodeid 计数不一致：%s"
        % mismatch
    )

    got = sum(rows.values())
    assert got == total, (
        "§3.1 各行 collected 之和是 %d，但真实收集数是 %d；"
        "改测试后要同步这张表（合计行也要跟着改）" % (got, total)
    )



def _protocol_ratios() -> dict:
    with io.open(_PROTOCOL, encoding="utf-8") as fh:
        data = json.load(fh)
    rows = data.get("rows") or []
    assert rows, "evidence/perf_protocol.json 里没有 rows；先跑 evidence/bench_run.py"
    return {r["name"]: r["ratio"] for r in rows}


def _ratio_cell(text: str, name: str):
    """从 Markdown 表格里取出某用例那一行的「N.NN×」比值单元格。

    表格行长这样：
        | `hires_map` | `$map` 带回调 | 0.4686 | 0.2017 | **2.32×** | DCG 更慢 |
    取最后一个形如 `**N.NN×**` / `N.NN×` 的比值单元格。
    """
    for line in text.splitlines():
        if "`" + name + "`" not in line or not line.lstrip().startswith("|"):
            continue
        cells = [c.strip().strip("*").strip() for c in line.split("|")]
        for cell in cells:
            m = re.fullmatch(r"(\d+\.\d+)×", cell)
            if m:
                return float(m.group(1))
    return None


@pytest.mark.parametrize(
    "name",
    ["hires_reduce", "hires_map", "hires_filter", "hires_sort",
     "shape_list", "shape_dict", "shape_index", "shape_rows",
     "agg_container", "agg_direct", "optwide_hit", "optwide_missing"],
)
def test_report_ratio_matches_protocol(name):
    """验收报告 表格里的每个比值必须等于 `perf_protocol.json` 的实测值。"""
    protocol = _protocol_ratios()
    assert name in protocol, "perf_protocol.json 里没有用例 %s" % name
    want = round(protocol[name], 2)

    got = _ratio_cell(_read(_REPORT), name)
    assert got is not None, "验收报告 §5.1 表格里找不到用例 %s 的比值单元格" % name
    assert abs(got - want) < 0.005 + 1e-9, (
        "验收报告里 %s 的比值写成 %s×，实测（perf_protocol.json）是 %.4f×；"
        "重跑 evidence/bench_run.py 后同步此表" % (name, got, protocol[name])
    )


def test_readme_ratios_are_from_protocol():
    """README 里出现的每个比值单元格（``N.NN×``）必须能在 `perf_protocol.json` 找到同一个数。

    README 附录 B.7（分项实测表）已删除，性能数字统一收敛到
    `验收报告.md`。这条守护保留形状：以后
    谁在 README 里再写比值表格，数字必须来自同一次实测。
    """
    protocol = {round(v, 2) for v in _protocol_ratios().values()}
    text = _read(_README).splitlines()
    ratios = set()
    for line in text:
        if not line.lstrip().startswith("|"):
            continue
        for cell in line.split("|"):
            m = re.fullmatch(r"(\d+\.\d+)×", cell.strip().strip("*").strip())
            if m:
                ratios.add(round(float(m.group(1)), 2))
    stray = {r for r in ratios if r not in protocol}
    assert not stray, (
        "README 里这些比值在 perf_protocol.json 里找不到：%s。"
        "性能数字必须来自同一次实测（见 evidence/bench_run.py）" % sorted(stray)
    )


def _prose_ratio_pairs(text: str) -> list:
    """抽出「反引号用例名 + 空格 + `N.NN×`」形态的散文件比值对。

    返回 `[(行号, 用例名, 比值), ...]`。只认这一种形态，因为架构文档里
    还有大量**微基准**比值（`$zip` 1.45–1.61×、`hires_map` 1.12× 的 itype
    收益等），它们本来就不在 `perf_protocol.json` 里，扫所有 `N.NN×` 会
    大面积误报。
    """
    pat = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`\s+(\d+\.\d+)×")
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in pat.finditer(line):
            out.append((lineno, m.group(1), float(m.group(2))))
    return out


def _is_protocol_attributed(line: str) -> bool:
    """这一行是否把比值归因到验收报告（= 协议口径），而不是微基准。

    这是区分「协议口径」与「微基准」的唯一可靠信号：
    `:542` 写「协议口径复测见验收报告 §5.1（`hires_map` 1.30×…）」，
    而 `:548` 的 `hires_filter` 1.008× 是局部绑定 on/off 的微基准、
    `:559` 的 `hires_map` 1.12× 是 itype 的微基准 —— 三者都用反引号
    包了用例名，**光看「反引号用例名 + 比值」分不开**。
    """
    return "验收报告 §5" in line


def test_arch_doc_prose_ratios_are_from_protocol():
    """架构文档里**归因到验收报告**的散文件比值，必须是 `perf_protocol.json` 的同一个数。

    背景：`:542` 曾长期写「`hires_map` 1.85×」，而协议与验收报告早已是
    1.30×（`perf_protocol.json` `ratio: 1.30018`）。三条既有守护
    （`test_report_ratio_matches_protocol`、`test_readme_ratios_are_from_protocol`、
    `test_report_conclusion_matches_protocol_directions`）只读
    `验收报告.md` / `README.md`，且只认 `|` 表格单元格，管不到架构文档
    散文里的括号数字 —— 于是这个陈旧副本活了 20 多个 commit。

    口径与 `test_report_ratio_matches_protocol` 一致：±0.005。
    """
    protocol = _protocol_ratios()
    text = _read(_ARCH)
    lines = text.splitlines()

    checked, bad, skipped = [], [], []
    for lineno, name, got in _prose_ratio_pairs(text):
        if not _is_protocol_attributed(lines[lineno - 1]):
            skipped.append((lineno, name, got, "非协议口径（微基准/其它）"))
            continue
        if name not in protocol:
            skipped.append((lineno, name, got, "用例名不在 perf_protocol.json"))
            continue
        want = round(protocol[name], 2)
        checked.append((lineno, name, got, want))
        if abs(got - want) >= 0.005 + 1e-9:
            bad.append(
                "%s:%d 写 `%s` %.3f×，协议是 %.4f×"
                % (os.path.basename(_ARCH), lineno, name, got, protocol[name])
            )

    skip_note = "；".join(
        "%d:%s %.3f×（%s）" % (n, nm, v, why) for n, nm, v, why in skipped
    ) or "无"
    assert not bad, (
        "架构文档里归因到验收报告的比值与 perf_protocol.json 不一致：\n  %s\n"
        "跳过清单（不参与判定，仅供审计）：%s"
        % ("\n  ".join(bad), skip_note)
    )
    # 防止这条守护退化成「什么都没扫到所以永远绿」。
    assert checked, (
        "架构文档里没有扫到任何「验收报告 §5」归因的比值，这条守护已失效；"
        "若确实删掉了这类引用，请一并删掉本测试。跳过清单：%s" % skip_note
    )


def test_report_ratios_match_protocol_names():
    """验收报告 的用例名集合必须与 `perf_protocol.json` 的 12 项**双向**一致。

    协议共 13 项： 只放 12 项主基准，第 13 项完整样例 `order_pipeline`
    在 单列（它的比值在本函数末尾单独核对，不增加一条参数化用例、
    从而不改动「收集数 1425」这个见诸多份文档的契约数字），所以这里按
    「协议 − {order_pipeline}」比对名字集合。

    原来的守护比的是「README B.7 的比值 ⊂ 报告」；README 附录 B 删除后改成正向
    契约：报告 与协议是同一批实测，既不许多也不许少。比值本身由
    `test_report_ratio_matches_protocol` 逐项核对，这里只管名字集合的完整性。
    """
    proto = set(_protocol_ratios()) - {"order_pipeline"}
    report = _read(_REPORT).splitlines()
    start = next((i for i, l in enumerate(report) if l.startswith("### 5.1 ")), -1)
    end = next((i for i, l in enumerate(report) if l.startswith("#### 5.1.1 ")), -1)
    assert start > 0 and end > start, (
        "验收报告里找不到 §5.1 / §5.1.1 两节（性能表结构变了？）")
    section = report[start:end]

    names = set()
    for line in section:
        m = re.match(r"\|\s*`([A-Za-z_]+)`\s*\|", line.strip())
        if m:
            names.add(m.group(1))
    missing, extra = proto - names, names - proto
    assert not missing and not extra, (
        "验收报告 §5.1 的用例名与 perf_protocol.json 不一致：\n  缺: %s\n  多: %s"
        % (sorted(missing), sorted(extra)))

    # 第 13 项（完整样例 order_pipeline）单列在，比值同样要等于协议快照。
    proto_all = _protocol_ratios()
    want = round(proto_all["order_pipeline"], 2)
    got = _ratio_cell(_read(_REPORT), "order_pipeline")
    assert got is not None, "验收报告 §5.2 表里找不到 order_pipeline 的比值单元格"
    assert abs(got - want) < 0.005 + 1e-9, (
        "验收报告里 order_pipeline 的比值写成 %s×，实测（perf_protocol.json）是 %.4f×；"
        "重跑 evidence/bench_run.py 后同步此表" % (got, proto_all["order_pipeline"]))

# --------------------------------------------------------------------------- #
# 3. 结果文件边界：报告里不得出现逐轮的工作区 / 未跟踪文件清单
# --------------------------------------------------------------------------- #

def _report_sections(text: str) -> list:
    """把报告切成 `(标题, 正文)` 块；` ``` ` 围栏内的 `#` 是注释不是标题。"""
    sections, title, buf, fenced = [], "(前言)", [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,4} ", line):
            sections.append((title, "\n".join(buf)))
            title, buf = line.lstrip("#").strip(), []
            continue
        buf.append(line)
    sections.append((title, "\n".join(buf)))
    return sections


def _prose_lines(body: str) -> list:
    """一节的**散文／项目符号**行：丢掉以 ``|`` 起头的 Markdown 表格行。

    第 3 条断言要禁的是「拿散文成段罗列未跟踪路径」这种逐轮清单；而 §3.1 那
    张逐个测试文件登记的表格正是**交付物清单的合法载体** —— 见
    ``test_report_has_no_per_round_workspace_inventory`` 的 docstring 原句
    「交付物清单该由 §3.1 的测试表表达」。表格行（含分隔行）一律以 ``|`` 起头，
    所以按行滤掉它们之后，统计范围就落回散文本身：散文里出现 2 条以上照样报红，
    一条都不放过。
    """
    return [line for line in body.split("\n")
            if not line.lstrip().startswith("|")]


def test_report_has_no_per_round_workspace_inventory():
    """`验收报告.md` 是结果文件，不得写入逐轮的未跟踪文件 / 工作区清单。

    负向守护，针对曾经存在的一节「本轮新增文件」：它把每轮 `git status` 的
    未跟踪路径（新增模块、bench 脚本、history 归档、新测试……）逐条列进交付
    文档。那是过程信息 —— 随轮次不断过期，且不承载任何可验收的结论。能力
    归属该由 README / 设计文档表达，交付物清单该由 §3.1 的测试表表达。

    三条断言都只问「报告里不许出现什么」：
    1. 不许出现「本轮新增」「工作区清单」这类逐轮过程章节标题；
    2. 不许把 `git status` 的 `??` 输出原样搬进报告；
    3. 任何一节的**散文／项目符号**里都不许罗列 2 条以上当前未跟踪的仓库路径
       —— 一条是允许的，成段罗列就是清单。统计只看散文，不看 Markdown 表格
       行（见 `_prose_lines`）：第 1 条已经说明交付物清单该由 §3.1 的测试表
       表达，那张表逐行登记全部测试文件本就是它的职责，把表格行数进「清单」
       会让两条断言互斥（表要全列 ↔ 不许列），所以这里按行排除表格行。

    读 `git status` 只为拿到「当前未跟踪路径」这个客观对照集；由工具生成的
    中间产物（`dcg.egg-info/`、`pytest.log`，见 `_is_generated_artifact`）与
    根目录运行时状态文件（`PROGRESS.md` / `PROGRESS_LOG.md`，见
    `_is_runtime_state`）不是对照对象。干净树时没有对照对象，直接 skip ——
    这条 skip 已登记在 `_CLEAN_TREE_SKIPPED`，并由 `_expected_skips()` 按当前
    工作区状态计入「收集数 - passed」的差额；判定口径见 `_tree_has_no_untracked_evidence`。
    """
    try:
        untracked = _git_untracked()
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - 无 git 环境
        pytest.skip("当前环境没有可用的 git")
    evidence = [p for p in untracked
                if not _is_generated_artifact(p) and not _is_runtime_state(p)]
    if not evidence:
        pytest.skip("干净树：没有未跟踪证据文件可对照")

    report = _read(_REPORT)

    banned = [h for h in (t for t, _ in _report_sections(report))
              if any(w in h for w in ("本轮新增", "工作区清单", "未跟踪文件"))]
    assert not banned, (
        "验收报告是结果文件，不得出现逐轮过程章节 %s：新增文件属于过程信息，"
        "能力归属写进 README / 设计文档，交付物清单写进 §3.1 的测试表" % banned)

    assert "?? " not in report, (
        "验收报告里出现了 `git status` 的 `??` 输出：未跟踪文件清单是过程信息，"
        "不属于验收结论")

    for title, body in _report_sections(report):
        prose = "\n".join(_prose_lines(body))
        listed = [p for p in evidence if p in prose]
        assert len(listed) <= 1, (
            "验收报告「%s」一节的散文里罗列了 %d 条当前未跟踪路径 %s：一节里成"
            "段列未跟踪文件就是「本轮新增文件」清单，请删掉，把结论留在能力／交付"
            "物语境里（表格行不在统计范围内 —— 交付物清单由 §3.1 的测试表表达）"
            % (title, len(listed), listed[:5]))


# --------------------------------------------------------------------------- #
# 4. 运行时状态：AGENTS.md 的规范条款 / 状态区的落盘形状
# --------------------------------------------------------------------------- #
#
# 上面三节守护的是「文档里的数字与代码对得上」。这一节守的是**规范本身**：
# `AGENTS.md` 的条款不产生任何代码，删掉也不会有别的测试变红，只能靠断言钉住。
#
# 本测试原先钉的是 `## 1. 目标锚` 一节（要求正文提 `objective` / `accept`）。
# 现行体例换了：目标 / 验收 / 状态与日志的**流程细节**迁进 `agent-charter` Skill
# （见 `AGENTS.md` 开头的「与 Skill 分工」与文末「加载条件」一节），`AGENTS.md`
# 自身只留八条行为原则 + 加载条件 + 轻量任务与持久化。所以这里改钉新体例的
# 结构与实质条款 —— 不是放宽：旧断言守「目标锚没被精简掉」，新断言守「八个原则
# 一个都没少、每节都还有实质条款、Skill 钩子与持久化约定仍在」。

_AGENTS = os.path.join(_ROOT, "AGENTS.md")


def _progress_path():
    """本会话状态区文件的路径；找不到返回 ``None``。

    `AGENTS.md` §7 起改为「状态区按会话隔离」：优先取环境变量 `DSH_SESSION_ID`
    对应的 `<会话标识>_PROGRESS.md`，平台不提供会话标识（或该文件不存在）时
    才退化为项目根的 `PROGRESS.md`。原来这里写死 `PROGRESS.md`，会话隔离后
    根目录不再有那个名字，三条断言会一起报「缺少 PROGRESS.md」。
    """
    sid = (os.environ.get("DSH_SESSION_ID") or "").strip()
    if sid:
        path = os.path.join(_ROOT, sid + "_PROGRESS.md")
        if os.path.isfile(path):
            return path
    path = os.path.join(_ROOT, "PROGRESS.md")
    return path if os.path.isfile(path) else None


#: `objective:` 里出现这些就算没写（模板占位符残留）。
_PLACEHOLDER_MARKS = ("<>", "TODO")

#: `AGENTS.md` §7 明确列为「必含」的四个轮询字段。
_REQUIRED_STATE_FIELDS = ("step", "updated_at", "lead_poll_at", "poll_count")

#: `teammates` 每项里最要紧的三个键。
_REQUIRED_TEAMMATE_KEYS = ("id", "subtask", "status")


def _field_value(text: str, field: str):
    """取 YAML 顶层标量字段的值；字段不存在返回 ``None``。

    只认**顶格**的 `field:` —— `PROGRESS.md` 的顶层字段都写在行首，
    缩进的那些属于 `teammates` 之类的子结构，不能被误当成顶层字段。
    """
    m = re.search(r"^%s:[ \t]*(.*)$" % re.escape(field), text, re.MULTILINE)
    return None if m is None else m.group(1).strip()


def _block_lines(text: str, field: str) -> list:
    """取 `field:` 之后、下一个顶格行之前的缩进行（YAML 块体）。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^%s:[ \t]*$" % re.escape(field), line):
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and not nxt[:1].isspace():
                    break
                body.append(nxt)
            return body
    return []


def _teammate_entries(text: str) -> tuple:
    """解析 `teammates:` 段，返回 `(条目列表, 是否声明为空)`。

    兼容两种写法：

    * YAML 缩进列表 —— 每项以 `- id: xxx` 开头，其后的缩进 `key: value` 归该项；
    * 空段 —— `teammates:` 后面没有缩进行，或直接写 `[]` / `未启用` / `无`。
    """
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.match(r"^teammates:[ \t]*", line)), -1
    )
    if start < 0:
        return [], True
    # 注意：冒号后为空**不等于**空段 —— YAML 的块写法就是 `teammates:` 后跟缩进列表。
    # 只有显式写 `[]` / `未启用` / `无` 才算声明为空；块体为空由下面的 entries 自然得出。
    if lines[start].split(":", 1)[1].strip() in ("[]", "未启用", "无"):
        return [], True

    entries, cur = [], None
    for line in lines[start + 1:]:
        if line.strip() and not line[:1].isspace():
            break  # 回到顶格 = 段结束
        m = re.match(r"^\s*-\s+([A-Za-z_]+):[ \t]*(.*)$", line)
        if m:
            cur = {m.group(1): m.group(2).strip()}
            entries.append(cur)
            continue
        m = re.match(r"^\s+([A-Za-z_]+):[ \t]*(.*)$", line)
        if m and cur is not None:
            cur[m.group(1)] = m.group(2).strip()
    return entries, False


def test_progress_md_has_objective():
    """`PROGRESS.md` 必须写清目标与验收：`objective` 非空、`accept` 至少一条。

    `AGENTS.md` §1 要求「开工第一件事：把**用户原话目标**与**验收条件**逐条写进
    `PROGRESS.md` 的 `objective:` / `accept:`，不许改写」，§2 的落盘前自检又要求
    「`objective` 非空；`accept` 条数 == 验收条数」。派单时实测全仓没有测试守护
    这两个字段的形状，于是漏写时没有任何机械信号 —— 这里把「写了」变成断言。

    只校验 `objective:` **那一行**冒号后的内容：目标是一句话，续行属于格式自由，
    不做限制（`_field_value` 只看行首，续行不会被拼进来）。
    """
    path = _progress_path()
    if path is None:
        pytest.skip("项目根没有状态区文件（AGENTS.md §7：状态只放项目根目录）")
    text = _read(path)

    objective = _field_value(text, "objective")
    assert objective is not None, (
        "PROGRESS.md 缺少顶层 `objective:` 字段（AGENTS.md §1：objective 是唯一目标来源）"
    )
    assert objective, (
        "PROGRESS.md 的 `objective:` 是空的（AGENTS.md §2：落盘前自检要求 objective 非空）"
    )
    hits = [mark for mark in _PLACEHOLDER_MARKS if mark in objective]
    assert not hits, (
        "PROGRESS.md 的 `objective:` 仍是模板占位符（含 %s）：%r" % (hits, objective)
    )

    assert re.search(r"^accept:[ \t]*$", text, re.MULTILINE), (
        "PROGRESS.md 缺少顶层 `accept:` 字段（AGENTS.md §1：验收条件要逐条写进 accept）"
    )
    body = _block_lines(text, "accept")
    items = [line for line in body if re.match(r"^\s+(?:[-*]|\d+[.)])\s+\S", line)]
    assert items, (
        "PROGRESS.md 的 `accept:` 下没有任何条目（AGENTS.md §1 要求逐条列出，至少 1 条）"
    )


def test_progress_md_has_runtime_state_fields():
    """`PROGRESS.md` 必须带四个轮询字段，且 `poll_count` 是整数。

    `AGENTS.md` §7 把 `step` / `updated_at` / `lead_poll_at` / `poll_count` 列为必含
    字段，§5 又要求「每轮更新 `lead_poll_at`/`poll_count`，无变化也写」，而 §5 的
    验收口径是「轮询记录缺失 = 验收不通过」。既然缺失等于验收不通过，就不该只靠
    人看 —— 这里逐字段断言存在性。

    只对 `poll_count` 做形态校验（规范要求它每轮累加，必须是非负整数）；
    `lead_poll_at` 允许写 `N/A`（会话刚开始、尚未轮询过），故不校验其格式。
    其余字段是自由文本，**不做** `len()` 或迭代断言 —— 例如 `next:` 是单行字符串
    不是列表，按列表处理会写出一条永远红的假守护。
    """
    path = _progress_path()
    if path is None:
        pytest.skip("项目根没有状态区文件（AGENTS.md §7：状态只放项目根目录）")
    text = _read(path)

    missing = [f for f in _REQUIRED_STATE_FIELDS if _field_value(text, f) is None]
    assert not missing, (
        "PROGRESS.md 缺少 AGENTS.md §7 的必含字段：%s（轮询记录缺失 = 验收不通过）"
        % missing
    )

    raw = _field_value(text, "poll_count")
    assert re.fullmatch(r"\d+", raw or ""), (
        "PROGRESS.md 的 `poll_count` 不是非负整数：%r（AGENTS.md §5 要求每轮累加）" % (raw,)
    )


def test_progress_md_teammates_entries_have_required_fields():
    """`teammates` 的每个条目必须含 `id` / `subtask` / `status` 三个键。

    `AGENTS.md` §7 规定 `teammates` 每项要写 id / subtask / status / last_output_at /
    last_poll_at / poll_count / retry_count / last_error_type / context_tokens /
    reuse_count。这里只钉最要紧的三键：少了 `status` 就无法判断该成员是否还在跑，
    少了 `subtask` 就无法判断它在干什么，少了 `id` 就无法对应到具体成员。

    团队未启用时 `teammates` 可能是 `[]` / `未启用` / 整段缺失 —— 这些情况直接
    **通过**，不 skip：本文件的 `_expected_skips()` 与 CI 的「收集数 - passed」
    契约绑定，只有登记表里点名的环境性跳过才允许出现在差额里，多一条 skip 就会
    让 `test_report_test_count_matches_collection` 红。
    """
    path = _progress_path()
    text = _read(path) if path else ""
    entries, _empty = _teammate_entries(text)
    if not entries:
        return  # 团队未启用 / 空列表：无事可校验

    bad = []
    for idx, entry in enumerate(entries, 1):
        missing = [k for k in _REQUIRED_TEAMMATE_KEYS if not entry.get(k)]
        if missing:
            bad.append(
                "第 %d 条（%s）缺 %s" % (idx, entry.get("id") or "<无 id>", missing)
            )
    assert not bad, (
        "PROGRESS.md 的 `teammates` 条目不完整（AGENTS.md §7）：\n  %s" % "\n  ".join(bad)
    )


def test_agents_md_keeps_principles_and_skill_hooks():
    """`AGENTS.md` 必须保留八条原则、Skill 加载条件与轻量持久化约定。

    目的：`AGENTS.md` 会随会话反复精简（本仓已删掉过 `task:` 字段、把「目标锚 /
    状态持久化」的流程细节迁进 `agent-charter` Skill）。精简时最容易顺手删掉的
    就是这些不产生代码、删了也没有别的测试会红的条款。这里钉住三件事：

    1. 八个 `## 原则N：` 二级标题**按序齐全**，且每节正文非空 —— 少一条原则、
       或把一节掏空成只剩标题，立刻红；
    2. `agent-charter` Skill 的加载条件一节仍在 —— 流程细节迁进 Skill 后，这个
       钩子是「该加载 Skill 时怎么知道」的唯一入口，不能连钩子一起精简掉；
    3. `## 轻量任务与持久化` 一节仍在，且仍交代「状态文件」「会话标识」——
       状态区怎么命名、凭什么隔离，全靠这两句。

    另外抽查几条**实质条款**仍在（不止标题在）：原则三的 `git commit` /
    `git push` 禁令、原则五的「不把未实际运行的检查写成通过」「不删除或禁用
    测试」「不缩小断言」「未验证」、原则七的「验收通过」。只查关键词，不查措辞
    —— 措辞可以改，条款不能消失。
    """
    assert os.path.isfile(_AGENTS), "项目根缺少 AGENTS.md（团队运行规范）"
    lines = _read(_AGENTS).splitlines()

    # 1. 八条原则：标题按序齐全 + 每节正文非空。
    heads = [i for i, line in enumerate(lines) if re.match(r"^##\s+原则[一二三四五六七八]", line)]
    titles = [lines[i] for i in heads]
    assert len(heads) == 8, (
        "AGENTS.md 里应有 8 条「## 原则N：」二级标题，实际找到 %d 条：%s"
        % (len(heads), titles)
    )
    order = [re.match(r"^##\s+(原则[一二三四五六七八])", t).group(1) for t in titles]
    assert order == ["原则%s" % c for c in "一二三四五六七八"], (
        "AGENTS.md 的八条原则顺序被打乱或改号了：%s" % order
    )
    for idx, start in enumerate(heads):
        end = heads[idx + 1] if idx + 1 < len(heads) else next(
            (i for i in range(start + 1, len(lines))
             if lines[i].startswith("## ") and i not in heads),
            len(lines),
        )
        body = "\n".join(lines[start + 1:end]).strip()
        assert body, "AGENTS.md 的「%s」一节只剩标题，正文被掏空了" % titles[idx]

    # 2. `agent-charter` Skill 的加载条件仍是显式一节（目标锚等流程细节的迁移入口）。
    skill = next(
        (i for i, line in enumerate(lines)
         if re.match(r"^##\s+`?agent-charter`?\s*Skill", line)), -1
    )
    assert skill >= 0, (
        "AGENTS.md 里找不到 `agent-charter` Skill 的加载条件一节：流程细节迁进 Skill "
        "后，这一节是「什么时候该加载」的唯一入口，不能随精简丢掉"
    )

    # 3. 轻量任务与持久化：仍交代状态文件与会话标识。
    light = next(
        (i for i, line in enumerate(lines) if re.match(r"^##\s+轻量任务与持久化", line)), -1
    )
    assert light >= 0, "AGENTS.md 里找不到「## 轻量任务与持久化」一节"
    light_end = next(
        (i for i in range(light + 1, len(lines)) if lines[i].startswith("## ")), len(lines),
    )
    light_body = "\n".join(lines[light + 1:light_end])
    for word in ("状态文件", "会话标识"):
        assert word in light_body, (
            "AGENTS.md「轻量任务与持久化」一节的正文里不再提「%s」：状态区怎么命名、"
            "凭什么隔离，全靠这段说明" % word
        )

    # 4. 实质条款抽查：只查关键词，不查措辞。
    def section(prefix: str) -> str:
        start = next(
            (i for i, line in enumerate(lines) if re.match(r"^##\s+" + prefix, line)), -1
        )
        assert start >= 0, "AGENTS.md 里找不到「## %s…」一节" % prefix
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines),
        )
        return "\n".join(lines[start + 1:end])

    safety = section("原则三")
    for word in ("git commit", "git push"):
        assert word in safety, (
            "AGENTS.md 原则三「安全与边界默认收紧」里不再提 `%s`：未经明确要求不得执行 "
            "Git 写入，这条禁令不能随精简丢掉" % word
        )

    verify = section("原则五")
    for word in ("不把未实际运行的检查写成通过", "不删除或禁用测试",
                 "不缩小断言", "未验证"):
        assert word in verify, (
            "AGENTS.md 原则五「测试与验证不可协商」里不再提「%s」：这几条是"
            "「不许为了变绿而放水」的底线" % word
        )

    accept = section("原则七")
    assert "验收通过" in accept, (
        "AGENTS.md 原则七「用户保留验收权」里不再提「验收通过」：Agent 不得替用户"
        "或独立验证者宣布验收通过"
    )
