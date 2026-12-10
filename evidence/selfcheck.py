"""本地自检：把仓库散落的验收步骤串成一条可重复的入口。

设计口径与 `evidence/accept.py` 一致：

* 三态 PASS / FAIL / **SKIP**。SKIP 永不算 PASS，必须写清缺哪个前提；
* 步骤失败了要能看到原始输出，不做静默降级；
* 退出码 0 表示「所有步骤 PASS 或按约定 SKIP」，任何 FAIL 都非 0。

步骤（默认 --quick）：

1. `docs`    文档/契约类测试（不用装 jsonata 也能跑）；
2. `accept`  `evidence/accept.py` 的静态门禁；
3. `oracle`  语料 ↔ 官方实现（jsonata-python）对拍，信息性统计（见下）。

`--full` 在最后追加整库 pytest。`--strict-oracle` 把「不在登记表里的对拍差异」
从提示升级为 FAIL。

对拍的判定很保守：只有两边都真的算出值才比较；DCG 未支持（gap/defect 例）
或官方实现直接抛错的行都记 SKIP，不进分子分母。`KNOWN_DIFFS` 里登记的是
`《JSONata 语法.md》§1.4.2` 已归档的保留差异——它们计入 `known` 桶而不是
`new` 桶，这样自检能持续盯着「有没有新的不一致混进来」。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
PY = sys.executable

#: 文档/契约类测试：只依赖仓库自身，任何一台机器都该能跑。
DOC_TESTS = [
    "tests/test_docs_consistency.py",
    "tests/test_doc_structure.py",
    "tests/test_doc_samples.py",
    "tests/test_jx_examples.py",
    "tests/test_jsonata_manual.py",
    "tests/test_sync_contract.py",
    "tests/test_repo_hygiene.py",
]

#: 已登记进《JSONata 语法.md》§1.4 / §1.4.2 的保留差异（表达式 -> 条款）。
#: 只登记「同一表达式在语料里就有确定期望值」的那些，避免把偶然差异洗白。
KNOWN_DIFFS = {
    "$count(null)": "§1.4.2 第 8 条",
    "$zip(null)": "§1.4.2 第 10 条",
    "$single(null)": "§1.4.2 第 11 条",
    "$spread(null)": "§1.4.2 第 11 条",
    "$distinct(null)": "§1.4.2 第 11 条",
    "$max(null)": "§1.4.2 第 11 条",
    "$min(null)": "§1.4.2 第 11 条",
    "$reverse(null)": "§1.4.2 第 11 条",
    "$formatBase(3.75)": "§1.4.2 第 12 条",
    "$fromMillis(-3.75)": "§1.4.2 第 13 条",
    "$.a['b']": "§1.4.2 第 14 条",
    # 下标里的裸名/变量是 DCG 的「动态键」语义，官方当成真值谓词过滤（§1.4 第 2 条）。
    "$.a[$.b]": "§1.4 第 2 条",
    "$.a[b]": "§1.4 第 2 条",
    "a[b]": "§1.4 第 2 条",
    # jsonata-python 把单元素结果塌缩成对象，2.2.2 文档与 DCG 都返回数组。
    "$match(s, /[0-9]+/)": "jsonata-python 的单元素塌缩（与 2.2.2 文档不符）",
}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    proc = subprocess.run(
        cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=timeout, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode, proc.stdout or ""


def _tail(text: str, n: int = 12) -> str:
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    return " / ".join(lines[-n:]) if lines else ""


def _canon(value):
    """把两侧结果归一成可比较的形态：dict 排序、list/tuple 递归、None 统一。"""
    if isinstance(value, dict):
        return tuple(sorted(((str(k), _canon(v)) for k, v in value.items())))
    if isinstance(value, (list, tuple)):
        return tuple(_canon(v) for v in value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# ---------------------------------------------------------------------------
# 步骤
# ---------------------------------------------------------------------------
def step_docs() -> tuple[str, str, str]:
    t0 = time.time()
    rc, out = _run([PY, "-X", "utf8", "-m", "pytest", "-q", *DOC_TESTS], timeout=900)
    dur = time.time() - t0
    if rc == 0:
        return "PASS", "%.1fs" % dur, _tail(out, 1)
    return "FAIL", "%.1fs" % dur, _tail(out, 14)


def step_accept() -> tuple[str, str, str]:
    t0 = time.time()
    rc, out = _run([PY, "-X", "utf8", "evidence/accept.py"], timeout=1200)
    dur = time.time() - t0
    if rc == 0:
        return "PASS", "%.1fs" % dur, _tail(out, 1)
    return "FAIL", "%.1fs" % dur, _tail(out, 14)


def _oracle_pairs():
    """产出 (case_id, expr, row, dcg_value) —— 只保留两边都能真算出来的行。"""
    sys.path.insert(0, str(ROOT / "tests"))
    import jx_corpus  # noqa: PLC0415 - 只在跑对拍时把 tests/ 挂进 path

    pairs = []
    skip = {"no-oracle": 0, "dcg-unsupported": 0, "dcg-extension": 0, "official-rejects": 0}
    import jsonata  # noqa: PLC0415 - 缺包时由调用方记 SKIP

    for path, _meta, i, case in jx_corpus.ALL:
        if case["expect"] in ("reject", "codegen-reject"):
            skip["no-oracle"] += 1
            continue
        if "`" in case["expr"]:
            skip["dcg-extension"] += 1      # 反引号是 DCG 扩展，官方没有对应写法
            continue
        obs = jx_corpus.observe(case)
        if obs.kind not in ("value", "undefined"):
            skip["dcg-unsupported"] += 1
            continue
        try:
            off = jsonata.Jsonata(case["expr"]).evaluate(case["row"])
        except Exception:  # noqa: BLE001 - 官方实现对这行就是不接受，记 SKIP
            skip["official-rejects"] += 1
            continue
        # DCG 的 undefined 与官方的 None/缺省同义（《JSONata 语法.md》§1.1 口径）。
        dcg_value = None if obs.kind == "undefined" else obs.value
        pairs.append(("%s:%d" % (path.stem, i), case["expr"], case["row"], dcg_value, off))
    return pairs, skip


def step_oracle(strict: bool) -> tuple[str, str, str]:
    try:
        import jsonata  # noqa: F401,PLC0415
    except ImportError:
        return "SKIP", "未安装 jsonata-python", "pip install jsonata 后可用"

    t0 = time.time()
    try:
        pairs, skip = _oracle_pairs()
    except Exception as exc:  # noqa: BLE001 - 自检要把异常如实报出来
        return "FAIL", "对拍崩了", "%.1fs %s: %s" % (time.time() - t0, type(exc).__name__, exc)

    agree, known, new = 0, [], []
    for cid, expr, _row, dcg_v, off_v in pairs:
        if _canon(dcg_v) == _canon(off_v):
            agree += 1
        elif expr in KNOWN_DIFFS:
            known.append((cid, expr))
        else:
            new.append((cid, expr, dcg_v, off_v))

    total = len(pairs)
    detail = "对拍 %d 行：一致 %d / 已登记差异 %d / 新差异 %d（SKIP: %s）" % (
        total, agree, len(known), len(new),
        ", ".join("%s %d" % kv for kv in skip.items()),
    )
    dur = "%.1fs" % (time.time() - t0)
    if new:
        head = "；".join("%s `%s` dcg=%r vs 官方=%r" % (c, e, d, o) for c, e, d, o in new[:8])
        if strict:
            return "FAIL", dur, detail + " —— " + head
        return "WARN", dur, detail + " —— " + head
    return "PASS", dur, detail


def step_full_tests() -> tuple[str, str, str]:
    t0 = time.time()
    rc, out = _run([PY, "-X", "utf8", "-m", "pytest", "-q"], timeout=3600)
    dur = time.time() - t0
    if rc == 0:
        return "PASS", "%.1fs" % dur, _tail(out, 1)
    return "FAIL", "%.1fs" % dur, _tail(out, 14)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="DCG 本地自检（验收步骤串联）")
    ap.add_argument("--full", action="store_true", help="追加整库 pytest")
    ap.add_argument("--strict-oracle", action="store_true",
                    help="对拍出现未登记差异即判 FAIL")
    ap.add_argument("--skip-accept", action="store_true", help="跳过 accept.py 门禁")
    ap.add_argument("--skip-oracle", action="store_true", help="跳过官方实现对拍")
    ap.add_argument("--json", type=pathlib.Path, default=None, help="把结果写成 JSON")
    args = ap.parse_args(argv)

    steps = [("docs", step_docs)]
    if not args.skip_accept:
        steps.append(("accept", step_accept))
    if not args.skip_oracle:
        steps.append(("oracle", lambda: step_oracle(args.strict_oracle)))
    if args.full:
        steps.append(("pytest", step_full_tests))

    results = []
    for name, fn in steps:
        t0 = time.time()
        try:
            status, dur, detail = fn()
        except Exception as exc:  # noqa: BLE001 - 步骤崩了也要有记录，不能静默
            status, dur, detail = "FAIL", "%.1fs" % (time.time() - t0), (
                "%s: %s" % (type(exc).__name__, exc))
        results.append({"step": name, "status": status, "duration": dur, "detail": detail})
        print("%-8s %-5s %8s  %s" % (name, status, dur, detail))

    failed = [r["step"] for r in results if r["status"] == "FAIL"]
    passed = [r["step"] for r in results if r["status"] == "PASS"]
    skipped = [r["step"] for r in results if r["status"] == "SKIP"]
    warned = [r["step"] for r in results if r["status"] == "WARN"]
    print("\n汇总：PASS %d（%s）｜ SKIP %d（%s）｜ WARN %d（%s）｜ FAIL %d（%s）"
          % (len(passed), ", ".join(passed) or "-",
             len(skipped), ", ".join(skipped) or "-",
             len(warned), ", ".join(warned) or "-",
             len(failed), ", ".join(failed) or "-"))

    if args.json:
        args.json.write_text(json.dumps({
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "python": sys.version.split()[0],
            "args": {"full": args.full, "strict_oracle": args.strict_oracle},
            "results": results,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("JSON 已写入 %s" % args.json)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
