"""仓库卫生：把反复踩过的三类平台/操作坑变成断言，而不是口头提醒。

背景（这三条每轮都重新踩，因为规范里只写着「必须」，没有任何东西会红）：

1. **BOM 坑**：用 PowerShell `Set-Content` 改文件会写入 UTF-8 BOM
   （`\\xef\\xbb\\xbf`）。Python 源码带 BOM 在 3.8+ 仍能 import，所以本地不报错；
   但 `sha1` 验收锚点、文档逐字节比对、`# dcg:` 块断言都会因为开头多三个字节而红，
   而且报错信息指向「内容不同」，不指向「多了 BOM」——排查代价极高。踩过两次。
2. **CRLF 坑**：仓库里 Markdown 与 Python 源必须是 LF。`.gitattributes` 写了
   `* text=auto eol=lf`，所以 **git blob 里 CRLF 已被规范化掉**，`git cat-file`
   看不出来；而 `core.autocrlf=true` 又让 checkout 出来的工作区可能是 CRLF。
   两件事叠在一起，导致「查 blob 漏报、查工作区误报」。本文件的强制面是
   **工作区字节**，但只覆盖实测确认为 LF 的子树（见 `_LF_ENFORCED`）。
3. **临时文件残留坑**：收尾要求清 `_tmp*` 与 `%TEMP%` 脚本，但没人检查；
   而规范写「收尾必须清临时文件并报残留数」，执行者就是被约束的人。

为什么不用 `pytest.mark.skip`：CI 的跳过计数是硬约束
（`tests/test_sync_contract.py` 的 `_ALWAYS_SKIPPED` 等登记表 + `_expected_skips()`），
本文件新增的任何 skip 都会算进总数并让那条断言红 —— 只有登记表里点名的环境性
跳过才允许出现在差额里。所以历史遗留一律用
**白名单常量 + 遍历时过滤**，不用 skip / xfail。

性能：CI 有 8 个平台 × 3 个 Python 版本的 job，本文件只起 **1 个** git 子进程
（`git ls-files -z`），其余全是本地字节读取，整体远低于 3 秒预算。
"""

from __future__ import annotations

import fnmatch
import os
import subprocess

#: 与 `tests/test_sync_contract.py:32` / `tests/test_packaging.py:26` 同一套定位方式，
#: 不要再自己推导第三份（三份不一致时，谁也不知道该信哪个）。
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 查 BOM 的扩展名。二进制（`.so` / `.pyd` / `.lock`）不在内 —— 它们的首字节
#: 完全可能恰好是 `EF BB BF`，那是数据不是 BOM。
_BOM_EXTS = frozenset(
    (".md", ".py", ".toml", ".yml", ".yaml", ".cfg", ".in", ".txt")
)

#: 这些目录里的文件即便被 git 跟踪也不查：`dist/`、`build/` 是构建产物，
#: `dcg/_accel/target/` 是 cargo 输出。它们由 `.gitignore` 挡着，出现被跟踪的
#: 情况只可能是 `git add -f`，那时该红的是别的东西。
_SKIP_PREFIXES = ("dist/", "build/", ".git/", "dcg/_accel/target/")
_SKIP_SEGMENTS = (".egg-info/",)

#: 根目录里**允许**存在的 `_tmp*` 条目。
#:
#: `_tmp` 是 `tests/conftest.py:66-67` 的 `_BUILD_ROOT`（`<root>/_tmp/build`），
#: 每次跑 pytest 都会被 `build_dir` 夹具 `makedirs` 出来，夹具只删自己的用例子目录、
#: 不删 `_tmp` 本身 —— 也就是说**只要跑过一次测试，根下就必然有 `_tmp/`**。
#: 把它算成残留会让本测试在整套里恒红（单独跑这个文件却绿，因为那时 `_tmp` 还没建），
#: 属于典型的"单跑绿、整套红"。它在 `.gitignore` 里，且路径由夹具决定，不是人手残留。
#:
#: 除它以外的 `_tmp*`（例如 `_tmp_head_verify/`、`_tmp2/`）仍然算残留。
_TMP_ROOT_ALLOWED = frozenset({"_tmp"})

#: 「被 git 跟踪、但工作区里没有」的**已知**白名单。
#:
#: `git ls-files` 读索引，工作区删了文件而索引没动时，路径仍会出现在清单里。
#: 那既不是磁盘状态也不是 HEAD 状态，字节检查必须先过滤掉它（`_existing`）。
#:
#: 为什么这里是白名单而不是「缺失就一律跳过」：**索引与工作区不一致本身是要被
#: 报告的事实**，只是这两条的成因已经查清并且不由本仓库的卫生规则裁决 ——
#: `PROGRESS.md` / `PROGRESS_LOG.md` 是运行时状态区，`AGENTS.md` 的「轻量任务与
#: 持久化」节规定状态按会话隔离（`<会话标识>_PROGRESS.md`），根目录下的固定名字
#: 于是被删掉了，但删除还没进索引。它们一旦真的不该存在，该做的是 `git rm`；
#: 在那之前，本文件的任务是「别让字节检查因为一个不存在的文件而红，同时别把
#: 缺失本身藏起来」—— 所以两个方向都断言（见 BOM 测试尾部）。
_ALLOWED_MISSING_TRACKED = frozenset({"PROGRESS.md", "PROGRESS_LOG.md"})

#: 历史遗留 BOM，豁免（全部在 `evidence/`，都是早期用 PowerShell 落盘的记录文件）。
#:
#: 为什么不直接清掉：这些是**历史证据**，内容是当时终端输出的原样快照，
#: 改字节就等于改证据；而且 `evidence/history/*.txt` 里还有 UTF-16 编码的同类文件
#: （见第 4 条测试），清理它们属于「重写历史记录」，不该由一次卫生加固顺手做。
#:
#: 新增条目必须先问：这是历史证据，还是新写坏的文件？后者应该修文件，不是加白名单。
_BOM_ALLOWED = frozenset({
    "evidence/history/full_green_snapshot.txt",
    "evidence/history/pytest_final_t3.txt",
    "evidence/history/pytest_final_v2only.txt",
    "evidence/history/pytest_full_suite.txt",
    "evidence/history/tree_state_timeline.txt",
    "evidence/history/v2_defect_lambda_assign.txt",
    "evidence/history/v2_early_probe.txt",
    "evidence/history/v2_final_check.txt",
    "evidence/history/v2_p0_optional_dropped.txt",
    "evidence/history/v2_p0_undef_and_build.txt",
    "evidence/history/v2_pytest_current.txt",
    "evidence/pytest_gate_trap/output.txt",
    "evidence/pytest_gate_trap/test_01_mod_skip.py",
    "evidence/pytest_gate_trap/test_02_skipif.py",
    "evidence/v2_sentinel_probe.txt",
})


def _enforced_lf(rel: str) -> bool:
    """该路径是否属于「必须 LF」的强制面。

    实测依据（2026-11-08，165 个跟踪文件）：
    * `dcg/**/*.py` 与 `tests/**/*.py`：CRLF 命中 **0**；
    * 全部 `.md`：CRLF 命中 **0**；
    * 但 `examples/readme_complex.py` 有 71 处 CRLF、`evidence/**` 有若干 ——
      历史遗留，且都在 `.gitattributes` 的 `eol=lf` 之外从未被重写。

    所以强制面定为「全部 `.md` + `dcg/`、`tests/` 下的 `.py`」：这是本项目真正
    要求 LF 的部分（文档要被逐字节比对，源码要被 sha1 锚定），且当前全绿。
    没有把 `examples/` 与 `evidence/` 一并强制，是因为那会让本测试**当天就红**，
    而它们不参与任何字节级验收。
    """
    if rel.endswith(".md"):
        return True
    return rel.endswith(".py") and (
        rel.startswith("dcg/") or rel.startswith("tests/")
    )


def _excluded(rel: str) -> bool:
    """构建产物目录，一律不查。"""
    if rel.startswith(_SKIP_PREFIXES):
        return True
    return any(seg in rel for seg in _SKIP_SEGMENTS)


def _tracked_files() -> list:
    """被 git 跟踪的文件，正斜杠相对路径，按字典序。

    三个细节，缺一个就会在中文路径上炸：
    * `-c core.quotePath=false`：否则 `git ls-files` 会把中文路径转成
      `"\\346\\226\\207..."` 的八进制转义，`os.path.join` 拿不到真文件；
    * `-z`：NUL 分隔，避免路径里的空格（本仓库有 `DCG 整体设计方案与架构文档.md`）；
    * 显式 `encoding="utf-8"` 交给 git 的 `i18n.commitEncoding`，不靠平台默认
      （Windows 默认 GBK 会把中文路径解成乱码）。
    """
    out = subprocess.run(
        ["git", "-c", "core.quotePath=false", "ls-files", "-z"],
        capture_output=True, cwd=_ROOT,
    ).stdout
    names = [p.decode("utf-8") for p in out.split(b"\x00") if p]
    return sorted(names)


def _tracked_missing(files: list) -> list:
    """被 git 跟踪、但工作区里已经不存在的路径。

    `git ls-files` 读的是**索引**，不是工作区。文件被删掉却没 `git rm`
    （或删了还没来得及提交）时，索引里仍然列着它 —— 这份清单于是既不是
    「磁盘上有什么」，也不是「HEAD 里有什么」。下面的字节检查只能查磁盘，
    所以必须先把它挑出来：读它的字节只会得到 `FileNotFoundError`。
    """
    return sorted(rel for rel in files
                  if not os.path.isfile(os.path.join(_ROOT, rel.replace("/", os.sep))))


def _existing(files: list) -> list:
    """`files` 里在工作区真实存在的那些；顺序不变。

    只用它喂给 `_read_bytes` 做字节检查。「索引里有、磁盘上没有」不是静默
    忽略项：那件事由 `test_tracked_text_files_have_no_bom` 里的缺失断言单独
    守护，缺一个白名单外的文件照样会红。
    """
    missing = set(_tracked_missing(files))
    return [rel for rel in files if rel not in missing]


def _read_bytes(rel: str) -> bytes:
    with open(os.path.join(_ROOT, rel.replace("/", os.sep)), "rb") as fh:
        return fh.read()


def _candidates(rel: str) -> bool:
    """要查的文本文件：扩展名命中，且不在产物目录里。"""
    return not _excluded(rel) and os.path.splitext(rel)[1].lower() in _BOM_EXTS


# --------------------------------------------------------------------------- #
# 1. BOM
# --------------------------------------------------------------------------- #

def test_tracked_text_files_have_no_bom():
    """所有被跟踪的文本文件不得以 UTF-8 BOM 开头（历史证据白名单除外）。

    为什么这条值得一条测试：BOM 不改变 Python 的 import 结果，本地一切正常，
    只在「逐字节比对」的地方炸，而炸点离原因很远（`sha1` 不符、`# dcg:` 块不等）。

    字节检查只能查**磁盘上存在的**文件；索引里还挂着而工作区已删的路径见
    `_ALLOWED_MISSING_TRACKED`，它们的台账在这里一并断言 —— 白名单外的缺失
    会红，白名单自己过期（文件又回来了 / 不再是跟踪文件）也会红。
    """
    files = _tracked_files()
    offenders = []
    for rel in _existing(files):
        if not _candidates(rel) or rel in _BOM_ALLOWED:
            continue
        if _read_bytes(rel).startswith(b"\xef\xbb\xbf"):
            offenders.append(rel)

    assert not offenders, (
        "以下被跟踪文件以 UTF-8 BOM 开头，请用 `python` 二进制读写重写为无 BOM：\n  "
        + "\n  ".join(offenders)
        + "\n（PowerShell 的 `Set-Content` 会写 BOM，禁止用于改仓库文件）"
    )

    # 白名单防腐：条目必须仍然是被跟踪的真实文件。文件被删/被改名后白名单若不跟着
    # 更新，就会变成一条永远匹配不到东西的装饰，下次真出问题时会掩盖它。
    tracked = set(files)
    stale = sorted(p for p in _BOM_ALLOWED if p not in tracked)
    assert not stale, "BOM 白名单里有已不存在（或已不被跟踪）的路径，请清理：%s" % stale

    # 「索引里有、工作区没有」的台账：不藏、也不无限期容忍。
    missing = _tracked_missing(files)
    unexpected = [p for p in missing if p not in _ALLOWED_MISSING_TRACKED]
    assert not unexpected, (
        "以下文件仍在 git 索引里但工作区已删除（多半是 `git rm` 漏了）：\n  "
        + "\n  ".join(unexpected)
        + "\n若是真该删，请 `git rm`；若只是临时挪走，请恢复后再跑测试。"
    )
    resolved = sorted(p for p in _ALLOWED_MISSING_TRACKED if p not in missing)
    assert not resolved, (
        "以下路径曾登记为「已删除但仍在索引」，现在工作区又有了 —— 白名单该清理：\n  "
        + "\n  ".join(resolved)
    )


# --------------------------------------------------------------------------- #
# 2. 换行
# --------------------------------------------------------------------------- #

def test_markdown_and_python_use_lf():
    """Markdown 与 `dcg/`、`tests/` 下的 Python 源不得含 CRLF。

    强制面见 `_enforced_lf` 的注释（依据是实测：这三类当前 CRLF 命中为 0）。
    注意本测试查的是**工作区字节**而不是 git blob —— blob 里 CRLF 早被
    `.gitattributes` 的 `eol=lf` 规范化掉了，查 blob 会恒绿，等于没测。
    """
    offenders = []
    for rel in _existing(_tracked_files()):
        if not _enforced_lf(rel):
            continue
        n = _read_bytes(rel).count(b"\r\n")
        if n:
            offenders.append("%s（%d 处）" % (rel, n))

    assert not offenders, (
        "以下文件含 CRLF，本项目要求 LF（`core.autocrlf=true` 会在 checkout 时\n"
        "把 LF 改回 CRLF，所以本地看到 CRLF 不一定是作者写坏的 —— 但仓库要求的是\n"
        "工作区也保持 LF）：\n  " + "\n  ".join(offenders)
    )


# --------------------------------------------------------------------------- #
# 3. 根目录残留
# --------------------------------------------------------------------------- #

def test_no_tmp_residue_at_repo_root():
    """仓库根一级不得残留 `_tmp*` 条目，也不得有 `*.orig` / `*.rej` 补丁残留。

    只扫根目录一级，不递归：`_tmp/` 是 `tests/conftest.py` 的构建根，
    递归进去必然扫到 `dcg/_accel/target/` 这种几万文件的目录，慢且无意义。

    注意这里查的是**物理残留**，不看 `.gitignore`：`.gitignore` 只影响 git 的
    视角，磁盘上那堆文件照样在，照样会被下一次 `os.walk` / 打包 / 归档捎上。
    """
    residue = []
    for name in sorted(os.listdir(_ROOT)):
        if name.startswith("_tmp") and name not in _TMP_ROOT_ALLOWED:
            residue.append(name)
        elif fnmatch.fnmatch(name, "*.orig") or fnmatch.fnmatch(name, "*.rej"):
            residue.append(name)

    assert not residue, (
        "仓库根目录残留临时/补丁文件，收尾时必须清掉（AGENTS.md §8）：%s" % residue
    )


# --------------------------------------------------------------------------- #
# 4. 编码
# --------------------------------------------------------------------------- #

def test_tracked_files_are_utf8_decodable():
    """Markdown 与 `dcg/`、`tests/` 下的 Python 源必须能以 UTF-8 严格解码。

    这条挡的是「用 cp1252 / GBK 写入」：本项目在 Windows 上踩过 cp1252 乱码
    （`'` → `â€™` 之类），文件本身仍能打开、测试仍能跑，只有文档里的中文会变成
    一串问号。UTF-16（首字节 `FF FE`）也会在这里被抓住 —— `evidence/history/`
    下有 8 个 UTF-16 的历史快照，它们不在本测试的强制面内（历史证据，见
    `_BOM_ALLOWED` 的注释），但**新写的文件**若落成 UTF-16 会立刻红。
    """
    failures = []
    for rel in _existing(_tracked_files()):
        if not _enforced_lf(rel):
            continue
        try:
            _read_bytes(rel).decode("utf-8")
        except UnicodeDecodeError as exc:
            failures.append("%s（%s）" % (rel, exc))

    assert not failures, (
        "以下文件不是合法 UTF-8，请确认写入时用的编码（Windows 上别用 cp1252/GBK）：\n  "
        + "\n  ".join(failures)
    )
