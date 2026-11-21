# 性能测量学前提（必须先读）

> 性能测量装置本身的核查结论。**在读完本节之前，任何基准比值都不应被引用为结论。**

## 1. 本机噪声底实测

测试条件：Python 3.13.3 / Windows / 同一函数、同一份 100000 行数据、连续 20 轮。

| 测量策略 | A/A 极差（max/min） | 可用性 |
|---|---|---|
| 单次调用 × 20 轮，取中位数 | **4.00×（400%）** | ❌ 完全不可用 |
| k=10 内部循环 × 20 轮 | 42% | ❌ 不可用 |
| **min-of-10，重复 8 轮** | **5.8%** | ✅ 可用 |
| **min-of-30，重复 6 轮** | **4.3%** | ✅ 可用 |

**原理**：系统噪声（调度、GC、页错误、后台进程）只会让耗时**变大**，不会变小，所以 `min` 是抗噪统计量，`median`/`mean` 会被最坏的轮次污染。

**判定阈值**：
- 差异 < 10%：**不宣称任何快慢**
- 差异 10%~20%：需 min-of-30 复测，且只能给出「疑似」
- 差异 > 20%：在 min-of-30 下可判，但必须给出 A/A 对照值

## 2. 已确证的两条事实（交错 min-of-k 测得）

对 `V2_CAP` / `V2_M0`（100000 行），DCG 产物 vs 朴素手写：

| 负载 | DCG | 朴素手写 | 比值 |
|---|---|---|---|
| CAP | ~381 ns/行 | ~358 ns/行 | **1.066×** |
| M0 | ~563 ns/行 | ~527 ns/行 | **1.067×** |

即：**在最简单的公开负载上，DCG 比朴素手写慢约 6.6%**，且该差距处于本机 10% 噪声线以下。

## 3. `_c=_o.append` 别名的争议（结论未定，勿据此改代码）

两次独立测量给出**相反**结论：单次测量去掉别名快 7.3%；交错 15 轮别名反而最快（但 B 的最小值只差 3.9%，中位数被污染）。两者都落在噪声线内，**当前不能判定**，在无可靠证据前**保持现状**；需要 min-of-30 的 A/B 测量才能裁决。

## 4. `order_pipeline` 与 `order_pipeline@shuffled`：数据顺序效应

**结论**：`order_pipeline` 有两套**不同源**的数据，任何 pipeline 数字都必须**同时声明用了哪套数据**，否则不可比。

| 口径 | 数据来源 | 抖动 | 含义 |
|---|---|---|---|
| **同源顺序数据**（协议口径） | `evidence/perf_runner.py` 的 `make_payload_readme()`：按 `hour` 字段**分组有序** | `data_src="sequential"` | 与 README B.5 的值同源，**只有它可比 Δ** |
| **shuffle 数据**（顺序对照） | `evidence/bench.py:make_orders`：末行有 `rnd.shuffle(...)` | `data_src="shuffled"` | 行序被打散，DCG 与手写**两侧同时变慢**，只能看比值、**不计入回归判定** |

**实测（N=100000，5 遍去最大最小取中间 3 遍，交错，BATCH=5，CPython 3.13.3）**：

| 口径 | DCG µs/行 | 手写 µs/行 | 比值 |
|---|---|---|---|
| `order_pipeline`（同源，`make_payload`） | 4.5240 | 1.6241 | **2.79×** |
| `order_pipeline@shuffled`（`make_orders`） | 6.9173 | 2.4561 | **2.82×** |

**判读规则**：

1. **绝对耗时不可跨口径比**：shuffled 比同源慢 +45.1%（DCG）/ +41.0%（手写），两侧同向同量级，是**数据顺序**（`hour` 分组有序 → 打散）带来的缓存/分支预测差异，**不是 DCG 的回归**；runner 里固定 `counts_for_regression = false`。
2. **比值才可跨口径比**：2.79× vs 2.82×（Δratio +2.9%），在 10% 噪声线内 → 顺序效应不影响 DCG/手写 的相对成本结构。
3. **回归判据**：只有同源那一行参与「与 `evidence/perf_protocol.json` 对比」；shuffle 行的 Δ 一律标注「仅供参考」。
4. **复现**：`python -X utf8 evidence/perf_runner.py --pipeline-data both` 同时产出两行；`--pipeline-data readme` 只测协议口径，`bench` 只测 shuffle 口径。

---

## 5. 基准数值的唯一来源：GitHub Actions CI

**策略**：仓库里所有基准数值（`验收报告.md` §5 的表格、`evidence/perf_protocol.json`）的唯一权威来源是
GitHub Actions workflow `benchmark`（`.github/workflows/benchmark.yml`，`ubuntu-latest` / Python 3.13）。
CI 跑次把 13 项协议结果写成 `perf_protocol_ci.json`，随 run 上传为 artifact `dcg-benchmark-<run_id>`（保留 90 天）。

**落盘流程**（workflow 本身不写回仓库，产物进仓库一律人工完成）：

1. 跑 `benchmark` workflow：push `main` 自动触发，或在 Actions 页 `workflow_dispatch` 手动触发；
2. 下载该 run 的 artifact `dcg-benchmark-<run_id>`，取其中的 `perf_protocol_ci.json`；
3. 用它覆盖 `evidence/perf_protocol.json`（逐字节复制，不手改任何数字）；
4. 按新数值同步 `验收报告.md` §5.1/§5.2 的比值、µs 与判定列；
5. 在 `验收报告.md` 的数据源说明里写明本次 `run_id` 与 `generated_at`（UTC，以 `+0000` 结尾）。

**本机跑次的定位**：`python -X utf8 evidence/bench_run.py --rows 100000` 只用于开发自查，
**不得**把它的结果写进任何 `.md`，也不得把它写出的 `evidence/perf_protocol.json` 当作正式数值。
判据是 JSON 顶层的 `provenance.source`：`local-provisional` = 还没换成 CI 跑次，`ci` = 来自 CI
（此时 `run_id` 非空、`generated_at` 以 `+0000` 结尾，`benchmark.yml` 里有一道断言守着这三条）。

**为什么不在本机跑**：本机噪声底见 §1；跨块抖动更大（`验收报告.md` §1.3 记 A/A `aa_median` 0.96%、
`aa_max` 1.88%，跨块 `cv_median` 4.92%、`cv_p90` 14.33%）。共享 runner 也不是零噪声，但它是中立机器、
每个跑次可追溯，且与 §5.5/§5.6 的既有口径一致。

**判定口径不变**：比值仍是**同一次跑次内** DCG µs/行 ÷ 手写 µs/行；`<0.90` 更快、`0.90~1.10` 持平、
`>1.10` 更慢，差值 <10% 一律只报持平。绝对 µs 只描述该跑次，跨跑次不可比。

**不是门禁**：`benchmark` workflow 只产出权威数值，不做 pass/fail；回归门禁仍是
`accel-bench --fail-on-regression`。
