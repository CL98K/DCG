# PROGRESS

```yaml
objective: 修正规范在 m05282 十九条与 m05311 十二条自述中暴露的缺口，落盘 19 项改动并自检至 0 失败（用户 m05282 / m05311 / m05319「改吧」）
accept:
  - [x] `python -X utf8 %TEMP%/ver37.py` 输出 CHECKS 23 / TOTAL FAILED 0
  - [x] 同上输出中「15 19项条文」行为 PASS（lack=[]），即 19 项改动条文全部在 AGENTS.md 与 temp/ 中可检索到
  - [x] `python -X utf8 C:/Users/black/Desktop/AGENTS/temp/verify.py C:/Users/black/Desktop/DCG/PROGRESS.md` 输出 TOTAL FAILED 0
  - [x] `python -c "import hashlib;..."` 比对 AGENTS.md 与 DCG/AGENTS.md 的 sha256 相等（ver37 判据 1c PASS）
  - [x] `temp/incident-index.md` 中 `^\| §\d` 行数 = 47 且每行含 §1-§9（ver37 判据 16/16b PASS）
  - [x] `%TEMP%` 下本会话产生的 .py 残留数 = 0
step: 23 项自检 0 失败；19 项改动已落盘并同步；等用户裁定是否提交工作区改动
state: done
done:
  - fix35.py 落盘 19 项：AGENTS.md 15 处（E1-E16、E18）、progress-log-template 加 spec-change 行、self-check 临时文件分界、incident-index +12 行
  - 新建 temp/verify.py（5,021 B / 143 行）：PROGRESS.md 通用校验器，17 字段 / 占位符 / x-y / state / 计数 / teammates 10 字段 / 时间格式 / BOM
  - fix36.py：写域外红点条两处标识符补反引号（`complete`、`--deselect`），改判据前先改文件
  - ver37.py 23 项判据：编码行尾 / 模板 BOM-CRLF / 副本 sha256 / 节结构 1-9 / 阈值表 15 行 / 正文无阈值数值 / W30 / W18 / 整行重复 / 文件名引用 / 第N节死引用 / §范围 / 模板§越界 / 绝对路径唯一 / 中英混写 / 旧口径 / 索引双向 / 占位符 / 表格列数 / verify.py 可跑 / 19项条文 / 索引条数 / 索引格式
  - 判据误报 7 处全部定位并修正（判据写错，非文件问题）：W18 按窗口判例外改按整行、绝对路径正则转义、混写豁免表补技术名词与选项编号、teammate 词边界、索引行前缀匹配、表格列数先剥 code span、E4 判据跟随改动
doing: 无
blocked: 无
risk: DCG 工作区改动 13 项未提交（提交属破坏性须用户授权）；temp/team.md「降级模型 1 次」是否算全局阈值待用户裁定
next: 等用户裁定（1）是否提交 DCG 工作区改动（2）team.md 降级模型阈值口径
eta: 无（等用户决策）
team_mode: 未启用（元任务豁免：规则维护属 Lead 管理项）
updated_at: 2026-11-08T22:33:00+08:00
lead_poll_at: N/A
poll_count: 0
brief_count: 1
full_count: 0
teammates: []
```
