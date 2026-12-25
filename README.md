# DCG

> DCG 是一个运行时代码生成器：用 JSON schema + JSONata 子集描述“怎么转”，在 build 期编译成固化的 Python 模块 `gen/<name>.py`，运行期直接运行，无解释器开销。

| 项 | 环境范围 |
| --- | --- |
| Python | 3.8 – 3.15（`requires-python = ">=3.8"`）。引擎与产物同一下限 |
| 操作系统 | Linux x64 / Windows x64 / macOS x64 / macOS arm64。CI 四个平台实跑：`ubuntu-latest`、`windows-latest`、`macos-15-intel`（x64）、`macos-latest`（arm64） |
| 第三方依赖 | 无。引擎与产物都只用标准库（`dependencies = []`） |
| 加速后端 | 可选 `dcg/_accel`（Rust，`abi3`）。有预编译产物就直接用，没有或版本不匹配自动退回纯 Python，语义不变 |

- 冻结契约：[DCG 接口实现细节文档.md](<DCG 接口实现细节文档.md>)（schema 规格、表达式语义、公开 API、能力边界、错误信息格式）
- 设计与取舍：[DCG 整体设计方案与架构文档.md](<DCG 整体设计方案与架构文档.md>)（整体设计方案、架构、关键决策与能力边界）
- JSONata 语法：[JSONata 语法.md](<JSONata 语法.md>)（分类手册 + 65 个函数 + 268 条可执行语料）
- 表连接设计：[DCG Join 能力设计.md](<DCG Join 能力设计.md>)（`$lookup`、索引、谓词、semi/anti、fanout 与已知缺口）
- 验收报告：[验收报告.md](<验收报告.md>)（测试、性能与 Join 基准证据；数字以报告注明的 CI 跑次为准）
- 验收与证据：[evidence/](evidence/)（`accept.py` 17 项门禁 + 冻结的 JSON/TXT；其中 Cython 端到端门禁在没有 C 编译器、或装了 C 编译器但没装 Cython 包时 SKIP，不阻塞；CI 属后者）

---

## 目录

- [0. 快速开始](#0-快速开始)
- [1. 适配场景](#1-适配场景)
- [2. schema 规格（契约见《DCG 接口实现细节文档》§2）](#2-schema-规格契约见dcg-接口实现细节文档2)
- [3. 表达式语法](#3-表达式语法)
- [4. 输出形态](#4-输出形态)
- [5. 表连接（`$lookup`）](#5-表连接lookup)
- [6. 能力边界（诚实清单）](#6-能力边界诚实清单)
- [7. 公开 API 与仓库结构](#7-公开-api-与仓库结构)
  - [7.1 公开 API](#71-公开-api)
  - [7.2 目录结构](#72-目录结构)
  - [7.3 分发形态](#73-分发形态py3-none-any-的-wheel-里为什么躺着-4-个平台二进制)
  - [7.4 三档生成模式（raw/debug/release）](#74-三档生成模式rawdebugrelease)
- [8. 验证结果与剩余边界](#8-验证结果与剩余边界)
- [附录 A：逐项样例](#附录-a逐项样例每个特性每个取值各一份)

## 0. 快速开始

```python
import dcg

schema = {
    "name": "order",
    "output": {"shape": "list"},
    "out": {"type": "object", "fields": {
        "sku":    {"type": "str",     "value": "$.0"},
        "qty":    {"type": "int64",   "value": "$.1"},
        "price":  {"type": "float64", "value": "$.2"},
        "amount": {"type": "float64", "expr": "qty * price"},
    }},
}

manifest = dcg.build(schema, "build", overwrite=True)   # 写 build/gen/order.py
code = dcg.generate(schema)                             # 产物源码
ns = {}
exec(compile(code, "<gen>", "exec"), ns)                # 编译期只 compile 一次
print(ns["run"]([["A-1", 2, 3.5], ["B-2", 1, 10.0]]))   # 跑数据
print(manifest)
```

本文约定的 `# dcg: <schema 名>` 是文档守护标记，不是生成器输出的一部分（完整约定见《DCG 整体设计方案与架构文档》§1.1）。别在代码块里新增该标记。

实跑输出：

```text
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  qty=R[1]
  price=R[2]
  _c([R[0],qty,price,(qty*price)])
 return _o

[['A-1', 2, 3.5, 7.0], ['B-2', 1, 10.0, 10.0]]
manifest: {'name': 'order', 'schema_sha1': '91d4ef0d42a092bc633067e25552b424c2b9f814', 'artifact': 'build\\gen\\order.py', 'trace_artifact': None, 'artifact_sha256': 'e4b9c1202f718d01ecb045ffe8e856aef7bd47a82128b9060c3e21df4dc69ce1', 'generator_version': '2.6.3.g1', 'runtime_helper_hash': '8c48af29ca17ee1c', 'lines': 8, 'chars': 130, 'cython': False, 'mode': 'debug'}
```

产物无条件把 `append` 绑到 `_c`（method hoisting，契约 §4.2 规则 2「零恒等赋值」的唯一豁免），所以循环里写 `_c(row)`。
`build()` 除了 `gen/<name>.py` 还会写一份并排的 `gen/<name>.manifest.json`，内容与返回值逐字相同。

命令行等价物（`-m dcg.build`；加 `--stdout` 只打印源码、不落盘；`-m dcg.codegen` 是同一个入口，
但会带一条 `runpy` 警告）：

```bash
$ python -X utf8 -m dcg.build examples/flight.json -o build_tmp
name: flight
schema_sha1: 3b06e057accb9b58b26efd2628e4b0bf7ffa7a47
artifact: build_tmp\gen\flight.py
lines: 10
chars: 210
```

> 这一组数字对应的是 `examples/flight.json` 这个 `shape:"list"` 的小 schema（9 个字段、无 helper）。

`build()` 返回的 manifest 键（三份文档共用同一张表，契约 §4.1）：

| 键 | 含义 |
| --- | --- |
| `name` | 产物模块名（= 规范化后的 `schema["name"]`） |
| `schema_sha1` | 规范化 schema 的 sha1（这次生成是从哪份输入来的） |
| `artifact` | 产物路径 `<out>/gen/<name>.py` |
| `trace_artifact` | trace 产物路径；`trace=false` 时为 `None` |
| `artifact_sha256` | 产物字节的 sha256（交付后校验落盘内容没被改过） |
| `generator_version` | 生成器版本 `<dcg 版本>.g1`（版本变了 ⇒ 产物语义可能变，旧产物要重生成） |
| `runtime_helper_hash` | `dcg.runtime` helper 的指纹（产物实际跑的是运行期 helper，这个值变了就说明语义来源变了） |
| `lines` / `chars` | 产物行数 / 字符数（报告项，不是门禁） |
| `cython` | 恒为 `False`：`build()` 只落 `.py` 产物，没有 Cython 版本；Cython 形态只能由 `generate(cython=True)` 直接取源码。实测编译成 C 扩展无稳定加速（13 项 `cy/py` 中位数 0.98×，仅行容器负载约 1.4×；验收报告 §5.4） |

目标文件已存在且内容不同时，必须显式 `overwrite=True`，否则 `SchemaError`（防静默覆盖）。

## 1. 适配场景

适合：任意「一种数据结构 → 另一种数据结构」的固定规则转换——扁平行、嵌套行、按行分组的多产物、字段改名与重组、按表达式取值。不适合：规则要运行期才定的场景，形态与表达式在 build 期固化。

---

## 2. schema 规格（契约见《DCG 接口实现细节文档》§2）

完整规格见 [DCG 接口实现细节文档.md §2](<DCG 接口实现细节文档.md>)。顶层结构：

```json
{
  "name": "flight",
  "input":  {"source": "$"},
  "output": {"shape": "list", "before": null, "after": null, "trace": false},
  "out":    {"type": "object", "fields": {"...": {"type": "...", "value": "..."}}}
}
```

| 顶层键 | 必填 | 说明 |
| --- | --- | --- |
| `name` | ✅ | `[A-Za-z_][A-Za-z0-9_]*`，决定产物名 `gen/<name>.py` |
| `input.source` | | 行集合在输入数据里的路径，语法同字段 `value`：缺省 / `"$"` = 整份输入就是行集合；`"$.a.b"` = 产物开头 `_d=_d['a']['b']`（裸下标取，缺键直接 `KeyError`） |
| `output` | ✅ | 缺了直接报 `SchemaError: output: 缺少必填键`；`{}` 合法并被规范化 |
| `out` | ✅ | 必须是 `{"type":"object","fields":{...}}`，字段名同样是标识符 |

`output` 的规范化结果（`dcg.validate()` 会把 schema 转成这个形状）：

```text
output:{} 规范化后:        {'shape': 'list', 'before': None, 'after': None, 'trace': False, 'where': None, 'expand': None}
```

### 2.1 取值三键：`value` / `const` / `expr`（恰好一个）

| 键 | 含义 | 例 | 编译期行为 |
| --- | --- | --- | --- |
| `value` | 行内路径 | `"$.0"`、`"$.a.b"`、`"$.5.a.1"` | 常量链折叠：`R[0]`、`R['a']['b']` |
| `const` | 常量 | `42`、`"x"`、`[1,2]` | 原样进产物 |
| `expr` | 表达式（JSONata，可含反引号内联 Python） | `"qty * price"`、`` "`len($.1)`" `` | 逐行编译成内联表达式 |

> 列表元素类型（可选键 `itype`）：`type:"list"` 的字段可以加 `"itype": "int64"`（八选一）声明元素类型，从而让 `$map`/`$filter` 回调里的算术/比较发裸代码：`[v for v in xs if (v>1)]`、`[(v*2) for v in xs]`，每元素省一次 helper 调用。它是声明式承诺——数据里出现 `null` 或别的类型时裸运算直接抛 `TypeError`（与 required 字段缺键同类，不静默兜底）。不写就表示元素类型未知。详见《DCG 接口实现细节文档》§2.3。

三键互斥是校验期强制的：

```text
SchemaError: out.fields.a: value/const/expr 必须恰好提供一个（给了 2 个: value、const）
SchemaError: out.fields.a: value/const/expr 必须恰好提供一个（一个都没给）
```

对照实测（三个字段分别用 `value` / `const` / `expr`，输入 `[[1],[2]]`）：

```python
"a": {"type": "int64", "value": "$.0"},      # R[0]
"b": {"type": "int64", "const": 42},         # 常量 42
"c": {"type": "int64", "expr": "b + 1"},     # 裸标识符 b 指的是字段 b
```

```text
产物: _c([R[0],b,(b+1)])          # 前面有 `_o=[]` 与 `_c=_o.append`
run([[1],[2]]):        [[1, 42, 43], [2, 42, 43]]
```

### 2.2 `type` 是声明，不是转换

`type` 只用于编译期选路（裸运算/内建调用能否内联、`$string` 能否内联——仅实参可证为整数时、运算走裸代码还是
helper）；它不决定是否生成 undefined 守卫——守卫只由 `optional` / `default` 决定，也不插入任何运行时转换，要转换请在表达式里写出来（`int($.x)`）。
八种类型的产物与结果见 §2.7；`cython=True` 时局部量一律 `cdef object`，与声明的 type 无关。

```text
no_coerce 产物: _c([R[0],_ix_get(R,1)])
run([[123,'abc']]): [[123, 'abc']]
```

### 2.3 `optional` / `default`：undefined 的两种处置

是否兜底由你决定，默认不兜底。产物按下面四档读值口径取值，自上而下命中即定（`default` 最优先，然后看 `optional`，最后看 `type` 决定安全链形态 `.get` 还是 `_ix_get`；`.get` 快链只对纯名字段路径成立，含整数下标的路径整条走 `_ix_get`；完整口径见接口文档 §4.4）：

| 情形 | 产物形态 | 缺数据时 |
|---|---|---|
| 带 `default`（无论有无 `optional`、无论 `type`） | `_df(_ix_get(...), <default>)` | `undefined` → 默认值 |
| 不写 `optional` 且不写 `default`（具体 `type` 与 `any` 同形） | 裸链 `R['a']['b']` / `R['zz']` | 抛 `KeyError`/`IndexError` |
| 写 `optional`，声明了具体 `type`（纯名字段路径） | `R.get('a',_U).get('b',_U)` | `undefined` → 该字段落成 `None` |
| 写 `optional`，`type: "any"` | `_ix_get(_ix_get(R,'a'),'b')` | `undefined` → 该字段落成 `None` |

落值形态随字段形态：`list` 行 / `dict` / `rows` 字段落 `None`；`type:"object"` 嵌套字段丢弃该键；`type:"list"` 位置行落 `None` 保位。`value` 与 `expr` 同形。

`optional` 的安全链有两种形态：

* 类型可判定且路径是纯名字段 → `dict.get(k, _U)` 链。中间层存在但不是字典（`null`/标量/数组）时抛 `AttributeError`，不额外兜底 —— 这是选择性的边界。
* `type: "any"` → `_ix_get` 链，完全 undefined 安全，中间层是 `null`/标量也不抛。

（为什么这样分档、两种链差多少，见 [DCG 整体设计方案与架构文档.md](<DCG 整体设计方案与架构文档.md>) §7.5。）

`default` 优先于 `type` 分档，所以 `optional` + 具体 `type` + `default` 走 `_df(_ix_get(...))`。

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _t1=_ix_get(R,0)
  a=None if _t1 is _U else _t1
  _c([a,R[1]])
 return _o

run([[7, 8]]):         [[7, 8]]
run([[7]]):            'IndexError: list index out of range'   # 非 optional 的 $.1 缺数据 = 抛错
```

行过滤的语义是「字段求值时缺数据就抛错」，不是「空行静默跳过」：产物里**没有** `if R:` 守卫，`optional` 只保护它自己那个字段，不改变行级行为。

缺值要给默认值，就在字段上加 `default`（JSON 常量，需与 `type` 相容，不能与 `fields` 同用）。产物里固化成一次 `_df(<expr>, <default>)`，不再生成 `None` 分支；值是 `null` 或其它正常值时原样返回。

```text
optional+default 产物: _c([_df(_ix_get(R,'n'),0),R['x']])
run([{'x': 8}]):        [[0, 8]]      # 缺 'n' -> 默认值 0
run([{'n': 5,'x': 8}]): [[5, 8]]
```

### 2.4 嵌套：只有一个键 `fields`

嵌套**必须显式声明**，而且只有一种写法：`fields`；具体形态由 `type` 决定：

| 意图 | 写法 | 运行期 |
|---|---|---|
| 嵌套具名对象 | `{"type":"object","fields":{...}}` | 带键的 dict |
| 嵌套位置行 | `{"type":"list","fields":{...}}` | 按字段声明顺序的 list，undefined 落 `None` 保位 |

`fields` 只能配 `type:"object"` 或 `type:"list"`，且不能是空对象。不带 `fields` 的列表字段必须用
`value` / `expr` 给出来源（如 `{"type":"list","value":"$.tags"}`）；只写 `{"type":"list"}` 不是合法
schema（`SchemaError: value/const/expr 必须恰好提供一个`）。

```json
"out": {"type": "object", "fields": {
  "doc":  {"type": "object", "fields": {
    "name": {"type": "str",   "value": "$.0"},
    "age":  {"type": "int64", "value": "$.1"}
  }},
  "tags": {"type": "list", "value": "$.2"}
}}
```

```text
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([{'name':R[0],'age':R[1]},R[2]])
 return _o

run([['n1', 7, ['x','y']]]):   [[{'name': 'n1', 'age': 7}, ['x', 'y']]]
```

嵌套 `fields` 是独立作用域：同层字段可按裸名互相引用（前向引用合法），内层可引用外层，
内层同名字段遮蔽外层，外层看不到内层名字；成环报在本层路径上。

内层引用外层：外层字段在产物里就是局部变量，内层直接写裸名即可：

```json
"fields": {
  "city":  {"type": "str",   "value": "$.city"},
  "total": {"type": "int64", "expr": "$sum($.hours)"},
  "doc": {"type": "object", "fields": {
    "doubled": {"type": "int64", "expr": "total * 2"},
    "label":   {"type": "str",   "expr": "city & '-' & $string(doubled)"}
  }}
}
```

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  city=R['city']
  total=_sm(_ix_get(R,'hours'))
  _t1=(total*2)
  _c([city,total,_ob([('doubled',_t1),('label',_cc((city+'-'),_S(_t1)))])])
 return _o

run([{'city':'URC','hours':[1,2,3]}]):   [['URC', 6, {'doubled': 12, 'label': 'URC-12'}]]
```

内层同名遮蔽外层，外层不受影响（内层的 `city` 取 `$.alias`，外层的 `city` 仍是 `$.city`）：

```json
"fields": {
  "city": {"type": "str", "value": "$.city"},
  "doc": {"type": "object", "fields": {
    "city": {"type": "str", "value": "$.alias"},
    "seen": {"type": "str", "expr": "city"}
  }},
  "seen": {"type": "str", "expr": "city"}
}
```

```text
run([{'city':'URC','alias':'inner-city'}]):   [['URC', {'city': 'inner-city', 'seen': 'inner-city'}, 'URC']]
```

反过来，外层引用内层裸名不成立——内层名字不泄漏到外层（`doc.x` 与 `y: "x + 1"`）：

```text
SchemaError: out.fields.y.expr: 裸名 'x' 不是本次 schema 声明的字段；已声明: ['doc', 'y']（行内取值请写 $.x 或 $.路径）
```

同层裸名引用（正常示例）：

```text
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _t1=R['a']
  _t2=R['b']
  _c([_ob([('hourA',_t1),('hourB',_t2),('hourE',_ad(_t1,_t2))])])
 return _o

run([{'a':5,'b':7}]):   [[{'hourA': 5, 'hourB': 7, 'hourE': 12}]]
```

成环示例（同一层内互相引用）：

```json
"out": {"type": "object", "fields": {
  "a": {"type": "int64", "expr": "b"},
  "b": {"type": "int64", "expr": "a"}}}
```

```text
SchemaError: out.fields: 字段依赖成环: a -> b -> a
```

#### 2.4.1 `type: "list"` + `fields`：把对象输出成位置行

对象字段默认用 `type:"object"` + `fields` 输出具名 dict；把 `type` 换成 `"list"` 后按字段声明顺序
输出 list（undefined 落 `None` 保位），用来表达「这一列里每一行是一个位置 list」的结构
（`{"doc": [[...], ...]}`）：

```json
"output": {"shape": "dict"},
"out": {"type": "object", "fields": {
  "doc": {"type": "list", "fields": {
    "hour":  {"type": "list",  "value": "$.5.a"},
    "hourA": {"type": "int64", "value": "$.5.a.1"}}}}}
```

```text
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _a=R[5]['a']
  _c([_a,_a[1]])
 return {'doc':_o}

run(rows):  {'doc': [[[0, 1, 2, [1, 2, 3]], 1], ...]}
```

`fields` 只能配 `type:"object"` 或 `type:"list"`，与三键互斥：

```text
SchemaError: out.fields.who.fields: 只有 type 为 "object" 或 "list" 才能用 "fields"
```

### 2.5 数组：直接用 `value` / `expr` 给出

数组不在 schema 里逐元素重建，也不需要声明元素类型：整个列表由 `value` 引用或由 `expr` 算出，
然后原样传出。要换元素、换顺序、过滤，写在表达式里：

```json
"tags": {"type": "list", "value": "$.tags"}          // 原样引用输入里的列表
"top":  {"type": "list", "expr": "$sort($.tags)"}    // 表达式算出一个新列表
```

```text
产物: tags=R['tags']; top=sorted(...)                // 原样传递 / 直发内建，不逐元素重建
"tags": {"type":"list","items":{"type":"str"}}  -> SchemaError: out.fields.tags: 未知键: items
```

schema 里没有 `items` 这个键，写它会报「未知键」；只想声明列表元素类型（不描述结构）用 `itype`，见 §2.1。

### 2.6 schema 就是输出契约

v2 **没有**"算出来但不输出"的机制（没有隐藏字段或临时变量层）。
`out.fields` 里的每个字段都会出现在输出行里，顺序即位置语义。

未知键一律在 build/validate 期报 `SchemaError`，`path` 指向出错的那一层：

```text
SchemaError: out.fields.a: 未知键: ext, name
```

### 2.7 八种 `type`：声明决定什么

`type` 八选一（`int64` / `int32` / `float64` / `str` / `bool` / `list` / `object` / `any`），必填；它决定编译期怎么选路（见下表），但不转换值。

八种类型放进同一份 schema 的实测（`output.shape="rows"`，输入一行
`{"n": 7, "small": 3, "f": 1.5, "s": "ab", "xs": [1, 2], "meta": {"city": "URC"}}`）：

| `type` | 字段写法 | 产物片段 | 结果 |
| --- | --- | --- | --- |
| `int64` | `{"type":"int64","value":"$.n"}` | `R['n']` | `7` |
| `int32` | `{"type":"int32","value":"$.small"}` | `R['small']` | `3` |
| `float64` | `{"type":"float64","expr":"$.f * 2"}` | `_ml(R['f'],2)` | `3.0` |
| `str` | `{"type":"str","value":"$.s"}` | `R['s']` | `'ab'` |
| `str`（可证内联） | `{"type":"str","expr":"$uppercase(code)"}` | `code.upper()` | `'AB'` |
| `bool` | `{"type":"bool","expr":"$.n > 3"}` | `_gt(_n,3)` | `True` |
| `list` | `{"type":"list","value":"$.xs"}` | `R['xs']` | `[1, 2]` |
| `object` | `{"type":"object","fields":{"city":...,"tag":...}}` | `{'city':R['meta']['city'],'tag':'ok'}` | `{'city': 'URC', 'tag': 'ok'}` |
| `any` | `{"type":"any","value":"$.zz"}` | `R['zz']` | 抛 `KeyError`（想缺键不抛、落 `None`，请加 `optional: true`） |

完整 schema 与产物（输出字段顺序 = 声明顺序）：

```json
{"name":"types8","output":{"shape":"rows"},"out":{"type":"object","fields":{
  "i64":  {"type":"int64",  "value":"$.n"},
  "i32":  {"type":"int32",  "value":"$.small"},
  "f64":  {"type":"float64","expr": "$.f * 2"},
  "code": {"type":"str",    "value":"$.s"},
  "txt":  {"type":"str",    "expr": "$uppercase(code)"},
  "flag": {"type":"bool",   "expr": "$.n > 3"},
  "xs":   {"type":"list",   "value":"$.xs"},
  "meta": {"type":"object","fields":{
      "city":{"type":"str","value":"$.meta.city"},
      "tag": {"type":"str","const":"ok"}}},
  "miss": {"type":"any",    "value":"$.zz","optional":true}}}}
```

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _n=R['n']
  code=R['s']
  _t1=_ix_get(R,'zz')
  miss=None if _t1 is _U else _t1
  _c([_n,R['small'],_ml(R['f'],2),code,code.upper(),_gt(_n,3),R['xs'],{'city':R['meta']['city'],'tag':'ok'},miss])
 return [{k:r[i]for i,k in enumerate(['i64','i32','f64','code','txt','flag','xs','meta','miss'])}for r in _o]

run: [{'i64': 7, 'i32': 3, 'f64': 3.0, 'code': 'ab', 'txt': 'AB', 'flag': True,
       'xs': [1, 2], 'meta': {'city': 'URC', 'tag': 'ok'}, 'miss': None}]
```

`miss` 带了 `optional`，产物在读值之后多出一次守卫（`_t1=_ix_get(R,'zz')` 与 `miss=None if _t1 is _U else _t1`）：缺键落 `None`。读法按声明分两种：具体类型走 `R.get(k,_U)` 快链，`any` 走 `_ix_get` 安全链。

同一个表达式，声明类型不同 → 产物不同（类型可证就发裸代码，否则走 helper）：

| 表达式 | 类型可证（如 `i64: int64`） | 不可证 / `any` |
| --- | --- | --- |
| `i64 + 1` | `(i64+1)` | `_ad(miss,1)` |
| `$string(i64)` | `str(i64)` | `_S(miss)` |
| `$uppercase(code)`（`code` 声明为 `str`） | `code.upper()` | `_up(_ix_get(R,'s'))` |
| `code & txt`（两字段都是 `str`） | `(code+txt)` | `_cc(_ix_get(R,'s'),_ix_get(R,'s'))` |
| `i64 = 7` | `(i64==7)` | `_eq(miss,7)` |
| `flag ? i64 : i32` | `(i64 if flag else i32)` | `(miss if flag else 1)`（条件表达式本身是裸的，分支各自按类型走） |

`$string` 的内联只在实参**可证为整数**时成立（此时 `str(x)` 与 `_S(x)` 逐值相同）；float 一律走 `_S`，因为两套格式化规则不等价：`str(2.0)` 给 `'2.0'` 而 `_S(2.0)` 给 `'2'`，`str(1e-7)` 给 `'1e-07'` 而 `_S(1e-7)` 给 `'1e-7'`，`str(True)` 给 `'True'` 而 `_S(True)` 给 `'true'`，`str([1,2])` 给 `'[1, 2]'` 而 `_S([1,2])` 给 `'[1,2]'`。

**已知残留**：位置式无声明路径（形如 `$string($.5.a.1)`，逐段都没有 `type` 可查）整数/浮点**证不出来**，这里沿用了「位置式即可信数值」的旧口径，仍发 `str(...)`。所以 `$.5.a.1` 里真出现 `2.0` 时会得 `'2.0'`（`_S` 应是 `'2'`）。要消除它得逐段推断位置式路径的元素类型（或要求 schema 显式声明），这会改变默认态产物字节，故本次只登记为限制、不做。

`value` 不写 `optional` 时，具体类型与 `any` 同形（都是裸下标，缺数据抛 `KeyError`）；写 `optional: true` 后按 §2.3 的四档口径取值——具体 `type` 走 `R.get(k,_U)` 快链，`any` 走 `_ix_get` 安全链，两者缺数据都落 `None`。

下面示例里 `a` 与 `zz` 都声明了 `optional: true`。

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _t1=_ix_get(R,'q')
  a=None if _t1 is _U else _t1
  _t2=_ix_get(R,'zz')
  zz=None if _t2 is _U else _t2
  _c([a,_df(_ix_get(R,'n'),0),zz])
 return _o

run([{'q':1}]):  [[1, 0, None]]
run([{'n':5}]):  [[None, 5, None]]
```

`cython=True` 只给局部量加 `cdef object`（所有类型一样，语义不变）：

```text
def run(_d,tables=None):
 cdef object _o
 cdef object R
 cdef object _c
 _o=[]
 _c=_o.append
  # ...（此处为行循环与 return，形态见 §0 与 §4）
```

---

## 3. 表达式语法

### 3.1 符号表

| 写法 | 含义 | 例 / 实跑结果 |
| --- | --- | --- |
| `$` | 当前行（整个行对象） | `value: "$"` → `_c([R])` |
| `$.名` / `$.数字` | 路径取字段（`.`） | `$.sku` → `R['sku']`；`$.5.a.1` → `R[5]['a'][1]` |
| `名称` | 裸标识符 = 已声明字段 | `qty * price` → `(qty*price)` |
| `$.名[下标]` | 动态下标（下标是字段或表达式） | 两层判定：①字段级 `optional`/`default` 决定下标访问——承载该下标的字段声明了 `optional`/`default` 时，整个下标访问走 `_ix_get(base, idx)`（基座同样走 `_ix_get`，不走 `.get` 快链）；required 字段内联裸下标 `R['a'][i]`（越界/缺键/类型不符即真实异常）；②`idx` 写裸名 `i` 时行首按字段绑定（`i=R['i']`），写路径 `$.i` 时发 `R['i']`（在 `_ix_get` 里是 `_ix_get(R,'i')`）。`$i` 是变量形态，构建期报 `SchemaError` |
| `$函数名(...)` | JSONata 函数调用（A/B/C 三类去重共 65 个，见 §3.4），路径读值类型不可证 → `_up(R['sku'])`；同一路径多处引用且所在位置有行首语句（`shape:"list"` 的行循环）时行首绑定 `_sku` 后发 `_up(_sku)`（`shape:"rows"` 整行压成一条推导式，没有行首语句可落）；裸名声明具体 `type` 才发内建方法 `sku.upper()`，声明 `any` 发 `_up(sku)` | `$sum($.xs)` → `_sm(R['xs'])`；裸名 `xs`（`type:"list"`）→ `_sm(xs)`；`$count` 等可证类型的函数才内联：`$count` 裸名 list 且 required → `len(xs)`，路径/any/optional → `_ct(...)`；`$length` 裸名 str → `len(...)`；`$uppercase` 裸名 str → `.upper()` |
| `function($x){ ... }` | 函数字面量（只作为 B 类高阶函数的回调） | `$map($.xs, function($x){ $x * 2 })` → `[_ml(x,2) for x in r['xs']]`（未用 `$position()`；使用 `$position()` 时才发 `_mp(..., lambda x,i: ...)`） |
| `` `...` `` | 反引号：内联 Python 表达式 | `` `str($.5.a.1) + str(hourB)` `` |
| `#` / `@` / `~>` / `..` / 正则 / `^` / `\|...\|` / `{k:v}` / `$eval` / `$$` | 位置绑定、join 绑定、变换、范围、正则、排序、分组、运行期求值、整篇文档根 | 一律 `Unsupported`（DCG 接口实现细节文档 §3.9）；`$$` 在 jx 编译层就拒绝 |

逐行函数白名单（DCG 接口实现细节文档 §3.4）摘要见 §3.4；三类函数共 65 个（A 类行内 55 / B 类高阶 7 / C 类非确定 4；`$sort` 同属 A/B，去重后 55+7+4−1=65），全部在 `dcg/jx/policy.py` 里按名字归类。其中 `$indexOf(str, sub)` 返回子串首次出现的字符位置（0 起）、找不到返回 `-1`，左侧不是字符串或任一侧是 undefined/null 时返回 undefined。它与动态下标是两件事：`$.a[b]` 在产物里直接发 `R['a'][b]`（`b` 是已声明字段）。

### 3.2 反引号内联 Python

- 内容必须是单个 Python 表达式（`ast.parse(mode="eval")` 校验，编译期只 `parse` 不 `exec`）。
- 段内可用 `$.` 链（任意深度，如 `$.a.b.c.d`）与裸字段名（裸名必须是本 schema 已声明字段）。
- 字符串字面量里的裸名不会被当成字段（`` `'hourB' + str($.5.a.1)` `` 只登记 `5.a.1`）。
- `__import__` / `open` 之类不会被拦——这是能力，也是风险（见 §6）。

```text
compile_expr('`__import__("os").getcwd()`') -> ('py', '__import__("os").getcwd()', [], (1, 1))
compile_expr('`1 +`')                        -> Unsupported: 第 1 列: 反引号段 Python 语法错误 不可逐行编译（invalid syntax（段内偏移 0）—— 必须是单个 Python 表达式)

深度链实测：
compile_expr('`$.a.b.c.d`') -> ('py', '$.a.b.c.d', ['a.b.c.d'], (1, 1))
```
```json
{"name": "deep",
 "output": {"shape": "list"},
 "out": {"type": "object", "fields": {"v": {"type": "int64", "expr": "`$.a.b.c.d`"}}}}
```

```python
# dcg: DOC_DEEP
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['a']['b']['c']['d']])
 return _o
```

```python
run([{'a': {'b': {'c': {'d': 41}}}}])   # -> [[41]]
```

`py{ ... }` 是语句块形式（可写多条语句、在 build 期展开成独立函数）；块内局部变量必须用
`let NAME = EXPR;` 声明，结尾 `return` 整个块的值：

```text
def _py0():
 __jx_0_t = 2
 return __jx_0_t * 3
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([_py0()])
 return _o

run([{'x':1}]):        [[6]]
```

块内的裸 `$` 是当前行本身（`before`/`after` 钩子里则是那份全量数据）；`_pyN` 是模块级函数，
所以它走形参：

```text
expr: py{ let t = `$`; return t + 10 }
->
 def _py0(_p0):
  __jx_0_t = _p0
  return __jx_0_t + 10
 def run(_d,tables=None):
  _o=[]
  _c=_o.append
  for R in _d:
   _c([_py0(R)])
  return _o
```

`$x` 与 `$$` 的区别：`$$`（整篇文档根）在编译层报 `Unsupported`；`$x` / `$i` 是变量引用，编成 `var` 节点后在生成器层报 `SchemaError: 行模式没有变量作用域`（唯一合法的变量是回调 `function($x){…}` 的形参）。两者都只在 build 期抛出。要取本行字段 `i` 请写裸名 `i` 或 `$.i`。

### 3.3 完整表达式示例

一段同时用到 `.upper()`、`+` 拼接与算术的行式表达式（`$.0` 是大写、`$.1` 拼 `$.2`、`$.2*2 + len($.1)`）：实跑 `run([['abc','xy',21]])` 得 `[['ABC', 'xy-21', 44]]`。

### 3.4 支持度总览（全部实测）

| 类别 | 数量 | 函数 / 构造 |
| --- | --- | --- |
| A 类·行内函数 | 55 | 字符串 25：`$string $uppercase $lowercase $trim $pad $contains $split $join $substring $substringBefore $substringAfter $replace $length $base64encode $base64decode $encodeUrlComponent $decodeUrlComponent $formatNumber $formatBase $indexOf $encodeUrl $decodeUrl $formatInteger $parseInteger $match`；数值 12：`$number $abs $floor $ceil $round $sqrt $power $sum $min $max $average $distinct`；布尔/类型 4：`$boolean $not $exists $type`；数组与对象 12：`$count $append $reverse $sort $merge $keys $values $lookup $spread $single $zip $clone`；时间 2：`$fromMillis $toMillis` |
| B 类·高阶函数 | 7 | `$map $filter $reduce $each $sift $groupby $sort`（回调必须是函数字面量 `function($x[, $i]){ ... }`；`$position()` 只在回调体内可用；`$groupby` 按回调返回的键分组，键按首见顺序） |
| C 类·非确定函数 | 4 | `$now() $millis() $random() $shuffle(...)`（结果不可复现；时钟/随机源可替换，见本文 §3.6） |
| 永久拒绝 | 10 个键 / 13 条现象 | `$eval` 与语法构造：区间 `a..b`、正则 `/re/`、位置绑定 `#`、join 绑定 `@`、排序 `^`、变换 `~>`/`\|...\|`、`reduce` 路径阶段 `{k:v}`、分组/聚合 `{...}`、不支持的路径形态（分组/字面量/调用的结果再接路径段、`$`/`$$` 当路径下标）、`$eval(...)` 本身 |

实跑统计：

```text
A 类行内函数:               55
B 类高阶函数:               ['$each', '$filter', '$groupby', '$map', '$reduce', '$sift', '$sort']
C 类非确定函数:              ['$millis', '$now', '$random', '$shuffle']
合计（$sort 同属 A/B，去重）:   65
永久拒绝构造:                ['bind_join', 'bind_pos', 'eval', 'group', 'path', 'range', 'reduce', 'regex', 'sort', 'transform']
```

这 10 个键与 `dcg.jx.policy.STRUCTURAL` 一一对应。展开成现象是 13 条（同一键可能对应多条，例如 `{...}` 在路径阶段与分组位置是两种），逐条见 `JSONata 语法.md` §16.2。键名：`eval` / `range` / `regex` / `bind_pos` / `bind_join` / `sort` / `transform` / `reduce` / `group` / `path`。`$$` 不在这 10 项内：它在 jx 编译层就报 `Unsupported`（见 §3.1 符号表末行）。

拒绝消息带列号，不降级；表中是 `str(e)` 原文（不含类名前缀）：

```text
'$eval($.a)':          '第 6 列: $eval 不可逐行编译（运行期求值任意表达式 = 运行期解释器入口 + 注入面）'
'$map($.a, $string)':  '第 5 列: $map 不可逐行编译（函数实参必须是函数字面量 function($x){...}）'
'1..5':                '第 2 列: 区间 a..b 不可逐行编译（需要序列语义）'
'/ab/':                '第 1 列: 正则字面量 不可逐行编译（要求拒绝）'
'$position()':         '第 10 列: $position() 不可逐行编译（只在函数字面量体内可用（序列上下文））'
'#.hour.3.2':          '第 1 列: 位置绑定 # 不可逐行编译（要求拒绝）'
'@$x':                 '第 1 列: join 绑定 @ 不可逐行编译（要求拒绝）'
'1 ~> $string':        '第 3 列: 变换操作符 ~> / |...| 不可逐行编译（要求拒绝）'
'`1 +`':               '第 1 列: 反引号段 Python 语法错误 不可逐行编译（invalid syntax（段内偏移 0）—— 必须是单个 Python 表达式）'
```

自己的逐行函数仍可通过 `Registry` 注册，名字**必须**带 `$`，且注册对象必须是模块级可导入的函数
（`abs` 这类内建对象可以，模块顶层的 `def` 可以，`lambda`/闭包不行）：

```text
Registry().fn("double", abs)  -> ValueError: Registry.fn: 名字必须形如 "$myfn"，收到 'double'
r = Registry(); r.fn('$double', abs)
compile_expr('$double($.0)', registry=r) -> ('rfunc', 'builtins.abs', [...], (1, 8))

r.fn('$inc', lambda x: x + 1); compile_expr('$inc($.0)', registry=r)
  -> Unsupported: 第 1 列: $inc(...) 不可逐行编译（qualname 是 '<lambda>'，不是模块级可导入的名字）
```

### 3.5 批量 / 高阶函数（A/B 类）：编译期展开成推导式或回调

`function($x){...}` 在编译期展开成推导式或回调——没用 `$position()` 时发列表推导式（`[_ml(x,2) for x in r['xs']]`），用了 `$position()` 才发 `_mp(..., lambda x,i: ...)`；`$reduce`/`$sort` 等发具名回调参数。运行期没有解释器，开销是每元素一次 Python 级调用（性能口径见验收报告）。函数体内还可以写 `py{}` 多语句块（块内只读原始行、不能引用回调参数），示例见 `JSONata 语法.md` §12。

> `$reduce(arr, function($a,$b){ $a + $b }, init)`（init 是字面量、`+`/`-`/`*` 三者之一）在 2.6.1 起走「守卫式内联」：能证明 `arr` 是 list 时直接发手写累加循环，证不出时发 `if type(...) is list:` 分支、非 list 交回通用 `_rd`。两条路径逐值等价（含 tuple / 非容器标量 / 空列表），前者的产物是纯 Python 循环、不经过回调派发。同样从 2.6.1 起，`dict` 形状的宽表（非直出列数 ≥ 5、无 `trace`、无跨行归并 `aggregate`）**不再要求**字段间有裸名互引才走单趟列直写；阈值与判据理由见架构文档 §7.5。

```python
schema = {
    "name": "agg",
    "output": {"shape": "rows"},
    "out": {"type": "object", "fields": {
        "total":   {"type": "float64", "expr": "$sum($.xs)"},
        "doubled": {"type": "any",     "expr": "$map($.xs, function($x){ $x * 2 })"},
        "big":     {"type": "any",     "expr": "$filter($.xs, function($x){ $x > 2 })"},
        "top":     {"type": "int64",   "expr": "$max($.xs)"},
        "label":   {"type": "str",     "expr": "$join($map($.xs, function($x){ $string($x) }), '+')"},
    }},
}
code = dcg.generate(schema)
ns = {}
exec(compile(code, "<gen>", "exec"), ns)
print(code)
print(ns["run"]([{"xs": [1, 2, 3]}]))
```

实跑输出：

```text
from dcg.runtime import *
def run(_d,tables=None):
 return [{'total':_sm(r['xs']),'doubled':[_ml(x,2) for x in r['xs']],'big':[x for x in r['xs'] if _gt(x,2)],'top':_mx(r['xs']),'label':_jn([_S(x) for x in r['xs']],'+')} for r in _d]

run:                   [{'total': 6, 'doubled': [2, 4, 6], 'big': [3], 'top': 3, 'label': '1+2+3'}]
```

（`shape: "rows"` 把整行压成一条推导式、没有行首语句可落，所以 `r['xs']` 内联 5 次；`shape: "list"` 的行循环才会行首绑定一次（如 `_xs=R['xs']`）。）

带比较器的 `$sort` 与 `$position()` 的回调第二位置参数是下标，`$sort($.xs, function($a,$b){$a > $b})` 与 `$map($.xs, function($v,$i){$i})` 均按此约定。

### 3.6 非确定函数：结果不可复现，产物字节可复现

`$now / $millis / $random / $shuffle` 从运行期注入的时钟与随机源取值，不用环境变量开开关；
替换成固定源后，同一份产物可以复跑出确定结果（性能/证据场景这么做）：

```python
import dcg.runtime as rt

class FixedClock:
    now_ms = staticmethod(lambda: 1700000000000)

class FixedRandom:
    random = staticmethod(lambda: 0.5)
    shuffle = staticmethod(lambda xs: list(reversed(xs)))

rt.CLOCK = FixedClock()
rt.RANDOM = FixedRandom()
# 之后 run(...)：$millis() -> 1700000000000、$random() -> 0.5、$shuffle([1,2,3]) -> [3,2,1]
```

```text
run:                   [[1700000000000, 0.5, [3, 2, 1]]]
产物字节可复现:               True
```

### 3.7 路径读值：行对象、动态下标与 undefined

| 场景 | 写法 | 产物 | 实跑 |
| --- | --- | --- | --- |
| 整行对象 | `value: "$"` | `_c([R])` | — |
| 动态下标（required） | `expr: "$.xs[i]"`（`i` 是另一字段） | `R['xs'][i]`（越界/缺键/类型不符 = 真实异常） | `run([{'xs':[10,20,30],'i':1}])` → `[[[10, 20, 30], 1, 20]]` |
| 动态下标（两层判定） | `expr: "$.xs[i]"` + `xs` 声明 `optional: true` | 层①字段级 `optional`/`default` 决定下标访问：required 字段内联裸下标 `R['xs'][i]`，optional/default 字段走 `_ix_get(base, idx)`；层②基座自身 optional/type 决定基座读法：required → 裸链，optional + 具体 type → `R.get('xs',_U)` 快链 + 守卫，optional + any → `_ix_get` + 守卫；基座是 `$.` 路径时无声明可依、一律 `_ix_get` 链 | 缺 `xs` 且表达式字段也 `optional` → `None`（实测 `[[None, 1, None]]`）；越界同样落 `None`；否则抛 `TypeError` / `IndexError` |
| 缺失路径 | `value: "$.zz"` + `optional: true`（`type: "any"`）或表达式里的 `$.zz` | `_ix_get(R,'zz')` + `None if _t1 is _U else _t1` | `[[{'a': 1}, False, None]]`（`$exists` 在守卫之前探测，见不到这个键 → `False`；字段值本身落 `None`。不写 `optional` 就是裸链 `R['zz']`，缺键抛 `KeyError`） |

动态下标 + 行对象的完整产物（基座 `xs` 为 required 的 `type:"list"`，`i` 为 `int64`）：

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  i=R['i']
  _c([R['xs'],i,R['xs'][i]])
 return _o

run([{'xs':[10,20,30],'i':1}]): [[[10, 20, 30], 1, 20]]
# run([{'xs':[1,2],'i':9}]) → IndexError: list index out of range（required 基座不做兜底）
```

---

## 4. 输出形态

`output.shape` 四选一，编译期固定（D8）。同一个 2 字段 schema + `[['A-1',2],['B-2',1]]`
（四个 `shape` 与 `before` / `after` / `trace` / `input.source` 的完整组合见 §4.4）：

| `shape` | 返回 | 实跑结果 |
| --- | --- | --- |
| `"list"`（默认） | 行列表（每行是位置列表） | `[['A-1', 2], ['B-2', 1]]` |
| `"dict"` | 列式：`{字段: [每行的值]}` | `{'sku': ['A-1', 'B-2'], 'qty': [2, 1]}` |
| `"index"` | `{行号: 行}` | `{0: ['A-1', 2], 1: ['B-2', 1]}` |
| `"rows"` | 行式：每行一个 `{字段: 值}` | `[{'sku': 'A-1', 'qty': 2}, {'sku': 'B-2', 'qty': 1}]` |

`shape="rows"` 的键序 = 字段声明序。

`shape="dict"` 的产物形状（注意尾部换了容器，行内仍是位置列表）：

```text
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0],R[1]])
 return {k:[r[i]for r in _o]for i,k in enumerate(['sku','qty'])}
```

`output` 有六个键：`shape` / `before` / `after` / `trace` / `where` / `expand`（后两个的用法见 §5.4 / §5.5）。取第一行直接 `run(...)[0]`。

### 4.1 `before` / `after`：数据级前处理与后处理

两个键是**整体数据 → 新数据**的转换钩子，每个都只求值一次，不在循环里逐行跑：

```text
def run(_d,tables=None):
  _d = _hb(<before>(_d))  # 1. 输入定位之后：拿到全量输入，返回的数据替换输入
  ...行循环与形状组装...
  return _ha(<after>(...))  # 2. 结果组装之后：拿到全量结果，返回的数据替换返回值
```

- `before` 收到的参数是经 `input.source` 定位后的全量数据；它返回的数据替换输入数据，
  之后的行循环遍历的就是它。
- `after` 收到的参数是全量处理后的结果（已经套用完 `shape`）；它返回的数据替换返回值。
- 两者都是可选的，不写就是原样透传。
- 钩子里的路径读法分两种，不要混写：`"= <JSONata 表达式>"` 里的 `$.a` 走安全取值（发 `_ix_get(D,'a')`，缺键得 undefined）；`py{}` 块里**没有** JSONata 那层保护，`$.链` 作为 `_pyN` 形参传入、调用处是 `D['a']` 裸下标，缺键直接抛 `KeyError`（要容错请在块内自己写 `D.get('a')`）。`@pkg.mod.fn` 是外部函数：产物里只有 `_d=_hb(_h0(_d))`，它收到整份数据，内部怎么取值由函数自己决定，不经过 DCG 的路径展开。

值的写法：

| 写法 | 含义 | 例 |
| --- | --- | --- |
| `"= <JSONata 表达式>"` | 对全量数据求值一次（`=` 前缀可省） | `"= $sort($, function($a,$b){ $a[0] > $b[0] })"` |
| `"@pkg.mod.fn"` | 调用该函数一次，返回值当新数据 | `"@mycode.prep"` |
| `"= py{ let …; return … }"` | 多语句块：块内 `let` 声明、唯一 `return`，对全量数据求值一次 | `"= py{ let rows = $.rows; return [r for r in rows if r['qty'] > 0] }"` |

#### 4.1.1 `before` 之一：JSONata 表达式

schema：

```text
{"name":"b1","output":{"shape":"list","before":"= $.rows"},
 "out":{"type":"object","fields":{"v":{"type":"int64","value":"$.0"}}}}
```

输入 `{"rows": [[9, 8], [7, 6]]}`：

```text
from dcg.runtime import *
def run(_d,tables=None):
 _d=_hb((lambda D:_ix_get(D,'rows'))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run({"rows": [[9, 8], [7, 6]]})   # -> [[9], [7]]
```

表达式里的裸 `$` 就是全量数据本身（不是某一行），所以 `$.rows` 取的是输入的 `rows` 键。
钩子被包成 `_hb((lambda D: ...)(_d))`：形参叫 `D` 而不是 `R`，因为它拿到的不是行。

高阶函数同样可用——下面是按每行首元素排序（比较器返回 `true` 表示交换）：

```text
"before": "= $sort($.rows, function($a,$b){ $a[0] > $b[0] })"
->
 _d=_hb((lambda D:_so(_ix_get(D,'rows'),lambda a,b:_gt(a[0],b[0])))(_d))
```

#### 4.1.2 `before` 之二：`py{}` 代码块（多语句）

`py{ ... }` 在钩子里不再是「一个表达式」，而是一段真正的函数体：
`let NAME = EXPR;` 声明局部、`return EXPR` 返回新数据。块内用 `$.路径` 引用全量数据的字段，
每个 `$.链` 变成钩子函数的一个形参。

```text
{"name": "b2",
 "output": {"shape": "list",
            "before": "= py{ let rows = $.rows; let keep = [r for r in rows if r[0] > 1]; return keep }"},
 "out": {"type": "object", "fields": {"v": {"type": "int64", "value": "$.0"}}}}
```

```text
def _py0(_p0):
 __jx_0_rows = _p0
 __jx_0_keep = [r for r in __jx_0_rows if r[0] > 1]
 return __jx_0_keep
def run(_d,tables=None):
 _d=_hb((lambda D:_py0(D['rows']))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run({"rows": [[1, 0], [2, 0], [3, 0]]})   # -> [[2], [3]]
```

块内也可以直接写裸 `$` —— 它就是那份全量数据本身，不必先 `let rows = $.rows`：

```text
{"name": "b2d",
 "output": {"shape": "list",
            "before": "= py{ let keep = [r for r in $ if r[0] > 1]; return keep }"},
 "out": {"type": "object", "fields": {"v": {"type": "int64", "value": "$.0"}}}}
```

```text
def _py0(_p0):
 __jx_0_keep = [r for r in _p0 if r[0] > 1]
 return __jx_0_keep
def run(_d,tables=None):
 _d=_hb((lambda D:_py0(D))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o

run([[1, 0], [2, 0], [3, 0]]) -> [[2], [3]]
```

`_pyN` 是模块级函数，看不到 `run()` 里的局部名，所以裸 `$` 走形参：块里出现裸 `$` 时，
该块末尾多接一个形参，调用处传 `D`（行内块传 `R`）。
块里也支持反引号段，段内 `$` 与块内 `$` 同义：

```text
"before": "= py{ let keep = `[r for r in $ if r[0] > 1]`; return keep }"
```

py{} 的完整语法见《DCG 接口实现细节文档》§3.8。也能直接用反引号段写单表达式：

```text
"before": "= `[r for r in $ if r]`"      # 丢掉 falsy 行（旧 filter:"$" 的等价写法）
->
 _d=_hb((lambda D:[r for r in D if r])(_d))
```

#### 4.1.3 `after`：结果组装之后再动一次

`after` 拿到的是形状已套用的全量结果，可以改写成任意返回结构：

> ⚠️ `$` 在 `after` 里代表什么，取决于 `output.shape` —— 这是最容易踩的一处：
>
> | `output.shape` | `after` 里 `$` 是 | `$count($)` 得到 |
> | --- | --- | --- |
> | `list` | 行数组 `[[..], [..]]` | 行数（正确） |
> | `index` | `{0: [..], 1: [..]}` | 恒为 1（一个对象算一个值） |
> | `rows` | `[{..}, {..}]` | 行数 |
> | `dict` | 列字典 `{'v': [..]}` | 恒为 1（同上） |
>
> 想在 `dict` 形状下数行数，要取一列：`$count($.v)`（`index` 形状同样取不到 `.v`）。
> `$merge([$, {...}])` 只对对象有意义 —— `shape: "list"` 时 `$` 是数组，
> `$merge` 返回 undefined，被 `after` 的返回值守卫拦下（`TypeError`）。
> 数组形状下再包一层请直接写对象：`{'n': $count($), 'rows': $}`（见下例）。

```text
{"output": {"shape": "list",
            "after": "= {'n': $count($), 'rows': $}"},
 "out": {"type": "object", "fields": {"v": {"type": "int64", "value": "$.0"}}}}
```

```text
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _ha((lambda D:_ob([('n',_ct(D)),('rows',D)]))(_o))

run([[1], [2], [3]]) -> {'n': 3, 'rows': [[1], [2], [3]]}
```

#### 4.1.4 两者共存：先 before，再行循环，最后 after

```text
{"name":"ba","output":{"shape":"list","before":"= `[r for r in $ if r[0] > 1]`","after":"= {'n': $count($)}"},
 "out":{"type":"object","fields":{"v":{"type":"int64","value":"$.0"}}}}
```

```text
def run(_d,tables=None):
 _d=_hb((lambda D:[r for r in D if r[0] > 1])(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _ha((lambda D:_ob([('n',_ct(D))]))(_o))
```

```python
run([[1, 0], [2, 0], [3, 0]])   # -> {'n': 2}
```

#### 4.1.5 外部函数形态

`before` / `after` 写 `@pkg.mod.fn` 时，产物头部按 qualname 解析一次、整批调用一次。
函数名可以带类名（`pkg.mod.Class.method`），所以产物不按最后一个点切模块，而是按 qualname 从长到短试模块地址：
先试 `pkg.mod.Class`、再试 `pkg.mod`、…、最后 `pkg`，第一个 `import` 成功的片段当模块，其余段逐级 `getattr`；
全部切法都失败才抛 `ImportError: 钩子函数不可导入: <qualname>`（与 `Registry` 注册函数的 `_x` 分派器同一套算法）：

```text
import importlib as _il
def _sh(q):
 s=q.rfind('.')
 while s>0:
  try:
   m=_il.import_module(q[:s]);o=m
   for k in q[s+1:].split('.'):
    o=getattr(o,k)
   return o
  except ImportError:
   s=q.rfind('.',0,s)
 raise ImportError('钩子函数不可导入: '+q)
_hq0='mycode.prep'   # 仅演示解析形态；mycode.prep 必须返回行集合
_h0=_sh(_hq0)
def run(_d,tables=None):
 _d=_hb(_h0(_d))
 _o=[]
  # ...（此处为行循环与 return，形态见 §0 与 §4）
 return _o
 # after 钩子（外部函数）时，最后一行改为：
 # return _ha(_h0(_o))    ← _h0 收整份结果，_ha 守卫返回值
```

**不要用 `json.dumps` 作 before：它返回字符串，会被 `_hb` 拒绝（`TypeError: output.before: 必须返回数组（行集合），得到 string`）。**

#### 4.1.6 常用写法对照

| 想要的效果 | 怎么写 |
| --- | --- |
| 丢掉 falsy 行 | `"before": "= `[r for r in $ if r]`"` |
| 按某个字段筛行 | `"before": "= `[r for r in $ if r['qty'] > 0]`"` |
| 不过滤 | 不写 `before` |
| 逐行改写行内容 | `"before": "= `[{'k': r[0] * 10} for r in $]`"` |
| 结果组装完再改写 | `"after": "= {'n': $count($), 'rows': $}"` |


### 4.2 `trace`

`output.trace=true` 时，`build()` 额外写一个独立调试产物 `gen/<name>.trace.py`（全局 `TRACE` 追加
`(原始行, 输出行)`），正式产物与 `trace=false` **逐字节相同**：

```text
manifest:              {'name': 't', 'schema_sha1': '...', 'artifact': 'out\\gen\\t.py', 'trace_artifact': 'out\\gen\\t.trace.py', 'cython': False}
TRACE=[]
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([1])
  TRACE.append((R,_o[-1]))
 return _o

run:                   [[1], [1]]
TRACE:                 [(['A-1'], [1]), (['B-2'], [1])]
```

上段是 `out/gen/t.trace.py` 的源码；正式产物 `out/gen/t.py` 不含 `TRACE` 标记行。

### 4.3 `input.source`

`input.source` 是行集合在输入数据里的路径，语法与字段 `value` 完全一样。写 `"$.index"`
就让产物在开头解包一层，写 `"$.a.b"` 就取 `data['a']['b']`：

```text
input.source="$.index" 产物: def run(_d,tables=None): / _d=_d['index'] / ...
run({'index':[['a'],['b']]}): [['a'], ['b']]

input.source="$.a.b"   产物: def run(_d,tables=None): / _d=_d['a']['b'] / ...
run({'a':{'b':[['a'],['b']]}}): [['a'], ['b']]
```

这条路径是 schema 声明的固定结构，所以产物用裸下标取、缺键直接 `KeyError`；
不写这个键（或写 `"$"`）则整份输入就是行集合，产物连这一行都不生成。

### 4.4 组合矩阵：同一份 schema，把四个开关组合跑全

§4.1–4.3 是逐个开关。这一节用一份更真实的订单 schema（`str` / `int64` / `float64` /
`list` / 嵌套 `object` 五类字段）把组合一次跑全。字段定义：

```json
{"name":"orders","output":{"shape":"rows"},"out":{"type":"object","fields":{
  "sku":   {"type":"str",    "value":"$.sku"},
  "qty":   {"type":"int64",  "value":"$.qty"},
  "amount":{"type":"float64","expr": "$.qty * $.price"},
  "tags":  {"type":"list",   "value":"$.tags"},
  "item":  {"type":"object","fields":{
      "sku":{"type":"str","value":"$.sku"},
      "qty":{"type":"int64","value":"$.qty"}}}}}}
```

两行输入（第二行 `qty=0`，用来验证 0 不被当成缺失；`tags` 一个非空一个空）：

```json
[{"sku":"A-1","qty":2,"price":3.5,"tags":["new"]},
 {"sku":"B-2","qty":0,"price":1.0,"tags":[]}]
```

| `output` 配置 | 返回表达式（产物尾部） | run 结果 |
| --- | --- | --- |
| `{"shape":"list"}` | `return _o` | `[['A-1', 2, 7.0, ['new'], {'sku': 'A-1', 'qty': 2}], ['B-2', 0, 0.0, [], {...}]]` |
| `{"shape":"rows"}` | `return [{k:r[i]for i,k in enumerate([...])}for r in _o]` | `[{'sku': 'A-1', 'qty': 2, 'amount': 7.0, 'tags': ['new'], 'item': {...}}, ...]` |
| `{"shape":"dict"}` | `return {'sku':[r[0]for r in _o],'qty':[r[1]for r in _o],'amount':[r[2]for r in _o],'tags':[r[3]for r in _o],'item':[r[4]for r in _o]}` | `{'sku': ['A-1', 'B-2'], 'qty': [2, 0], 'amount': [7.0, 0.0], 'tags': [['new'], []], 'item': [{'sku': 'A-1', 'qty': 2}, {'sku': 'B-2', 'qty': 0}]}` |
| `{"shape":"index"}` | `return {i:r for i,r in enumerate(_o)}` | `{0: ['A-1', ...], 1: ['B-2', ...]}` |
| `{"shape":"rows","before":"= `[r for r in $ if r['qty'] > 0]`"}` | 首行多 `_d=_hb((lambda D:...)(_d))` | `[{'sku': 'A-1', ...}]`（`qty=0` 那行在进循环前被剔掉） |
| `{"shape":"rows","trace":true}` | 正式产物不变；另生成 `orders.trace.py` | `TRACE` 里每行 `(原始行, 输出行)` |
| `{"shape":"rows"}` + `{"input":{"source":"$.index"}}` | 首行多 `_d=_d['index']` | 同 `rows`，但入参是 `{"index": [...]}` |

`shape="rows"` 的完整产物：

```text
from dcg.runtime import *
def run(_d,tables=None):
 return [{'sku':r['sku'],'qty':r['qty'],'amount':_ml(r['qty'],r['price']),'tags':r['tags'],'item':{'sku':r['sku'],'qty':r['qty']}} for r in _d]

run: [{'sku': 'A-1', 'qty': 2, 'amount': 7.0, 'tags': ['new'], 'item': {'sku': 'A-1', 'qty': 2}},
      {'sku': 'B-2', 'qty': 0, 'amount': 0.0, 'tags': [], 'item': {'sku': 'B-2', 'qty': 0}}]
```

`before` 只在行循环之前插一行（`_o=[]` 之前），循环体一个字符都不动：

```text
def run(_d,tables=None):
 _d=_hb((lambda D:[r for r in D if r['qty'] > 0])(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([...])
```

零行输入的容器差异：

| 形状 | `run([])` |
| --- | --- |
| `list` / `rows` | `[]` |
| `dict` | `{'sku': [], 'qty': [], 'amount': [], 'tags': [], 'item': []}`（每字段一个空列表） |
| `index` | `{}` |

校验期就会被拒绝的配置（全部实跑）：

| 配置 | 报错 |
| --- | --- |
| `{"before":"`sku`"}` | `SchemaError: out.fields: 裸名 'sku' 不是本次 schema 声明的字段；已声明: ['v']（行内取值请写 $.sku 或 $.路径）`（反引号段里的裸名是字段引用） |
| `{"after":"=`nofunc`"}` | `SchemaError: out.fields: 裸名 'nofunc' 不是本次 schema 声明的字段；已声明: ['v']（行内取值请写 $.nofunc 或 $.路径）` |

其余非法配置（`shape` 非枚举、`before` 布尔、`@f`、`= `、未知键、字段名冲突等）见 §A.10 的完整清单。

三条正交规则：`shape` × `before` × `after` × `trace` 相互独立，全部编译期固定，
同一组合的产物逐字节相同（`schema_sha1` 相同）；求值顺序是
**`before` → 行循环 → `shape` 组装 → `after`**，前两者各一次、不逐行；
`trace` 只改调试产物，正式产物不变。

---

## 5. 表连接（`$lookup`）

`$lookup` 是 2.2.3 起唯一的表连接入口：把左表每一行按键到右表取列/取整行/取一组，索引在运行期一次建好，行循环里只剩字典查找。设计取舍见 [DCG Join 能力设计.md](<DCG Join 能力设计.md>)，逐参数语法见 [JSONata 语法.md](<JSONata 语法.md>) §11。

> 两参 `$lookup(o, k)`（对象取键）已在 2.2.3 移除。 取对象字段请直接写 `$.path` / `$.a.b`；`$lookup` 只服务表连接。

### 5.1 场景

订单表 `orders`（左）要按 `cust` 拼上客户表 `customers`（右）的姓名与区域。右表 2 行，左表 3 行，其中第 3 行的 `cust=9` 在右表不存在。

```python
import dcg

schema = {
    "name": "orders_with_customer",
    "input": {"source": "$"},
    "output": {"shape": "rows"},
    "out": {"type": "object", "fields": {
        "order_id": {"type": "int64", "value": "$.id"},
        "amount":   {"type": "int64", "value": "$.amount"},
        # 取整行：右表命中时给一个 dict 副本，未命中给 undefined -> 落到 optional 字段的 null
        "customer": {"type": "object", "optional": True,
                     "expr": "$lookup($.cust, 'customers', 'id')"},
        # 只取一列：省掉整行 dict 的构造
        "region":   {"type": "str", "optional": True,
                     "expr": "$lookup($.cust, 'customers', 'id', 'region')"},
    }},
}

orders = [
    {"id": 10, "cust": 1, "amount": 120},
    {"id": 11, "cust": 2, "amount": 80},
    {"id": 12, "cust": 9, "amount": 30},     # 右表没有 9
]
customers = [
    {"id": 1, "name": "Ada", "region": "N"},
    {"id": 2, "name": "Bob", "region": "S"},
]

code = dcg.generate(schema)
ns = {}
exec(compile(code, "<gen>", "exec"), ns)
out = ns["run"](orders, tables={"customers": customers})
print(out)
```

实跑输出：

```text
[{'order_id': 10, 'amount': 120, 'customer': {'id': 1, 'name': 'Ada', 'region': 'N'}, 'region': 'N'},
 {'order_id': 11, 'amount': 80, 'customer': {'id': 2, 'name': 'Bob', 'region': 'S'}, 'region': 'S'},
 {'order_id': 12, 'amount': 30, 'customer': None, 'region': None}]
```

* 未命中不抛异常：`customer` 是 `None` 而不是报错，`region` 同理——这是「列值未命中 = `null`、整行未命中 = `undefined`」的口径，`optional` 字段再把 `undefined` 归一成 `None`。
* 整行是副本：`customer` 是 `dict` 浅拷贝，改它不会污染 `customers` 表。
* 索引只建一次：`run()` 内部第一句就按 `specs_of()` 的规格把 `customers` 建成哈希索引；左表逐行走 `_i0.gv(...)` / `_i0.gr(...)`。

#### 右表也可以是 CSV 形状

右表的行列表有两种形状，2.3.0 起都收：

```python
customers = [["id", "name", "region"], [[1, "Ada", "N"], [2, "Bob", "S"]]]   # 第一个元素是列标题
out = ns["run"](orders, tables={"customers": customers})
print(out)
```

实跑输出（与上面 dict 行右表**逐值相同**）：

```text
[{'order_id': 10, 'amount': 120, 'customer': {'id': 1, 'name': 'Ada', 'region': 'N'}, 'region': 'N'},
 {'order_id': 11, 'amount': 80, 'customer': {'id': 2, 'name': 'Bob', 'region': 'S'}, 'region': 'S'},
 {'order_id': 12, 'amount': 30, 'customer': None, 'region': None}]
```

* 两种形状：dict 行 `[{"id": 1, ...}, ...]`（旧口径），或 CSV 形状 `[[列标题...], [[行...], ...]]`（外层恰好两个元素）。判别按固定顺序、**不猜**：空序列 / 首元素是 dict → dict 形态；首元素是数组 → 只按 CSV 读；其余类型报错。
* 列名 → 下标：CSV 形状下取列是「列名查下标再 `row[i]`」。取一个不在列标题里的列名等同**缺列**，得 `None`——与 dict 行 `row.get` 同口径，也与上面的未命中口径一致。
* Table 构造时建立独立只读快照：内置 `dict` 递归转为只读映射，`list` 转为不可变序列，`set` 转为 `frozenset`；索引和 `Table.rows` 共享这份冻结快照。调用方之后修改原始输入不会改变 Table，也不能通过 `Table.rows` 或索引返回的行改写表数据。自定义对象按用户确认保留引用，其对象内部仍可能变化，因此需要自行保持稳定。
* 别把数据行摊平：`[["id","name"], [1,"a"], [2,"b"]]` 是错的（外层 3 个元素），会 `ValueError` 并给出正确写法；列数不符同样报错而不是静默补 `null`。完整规则与全部错误文案见 [DCG Join 能力设计.md](<DCG Join 能力设计.md>) §3.5。

### 5.2 产物长什么样

```python
from dcg.table import _tm as _dot
from dcg.runtime import *
_SP=[{'table': 'customers', 'key': 'id', 'mode': 'strict', 'strategy': 'one', 'kind': 'hash', 'hi': None}]
_g=globals()
def run(_d,tables=None):
 _T=_dot(tables,_SP)
 _i0=_T['customers'].s0
 _ix_get=_g['_ix_get']
 return [{'order_id':r['id'],'amount':r['amount'],'customer':None if (_v:=_i0.gr(_ix_get(r,'cust'))) is _U else _v,'region':None if (_v:=_i0.gv(_ix_get(r,'cust'),'region')) is _U else _v} for r in _d]
```

要点：

* `_SP` 是 `dcg.specs_of(schema)` 的结果，编译期固化进产物；`_tm(tables, _SP)` 按它建索引并返回 `{表名: Table}`。
* 槽位号就是 `specs_of()` 的下标：`_i0` ↔ `_T['customers'].s0`。同规格的多处 `$lookup` 会共用一个槽位。
* 没有 `$lookup` 的 schema 生成的 `run` 也是同一个签名 `def run(_d,tables=None):`——签名不随 schema 变化。此时 `tables` 被忽略：产物里不出现 `_SP`、不出现 `_dot` / `_tm`、也不 import `dcg.table`，所以 `run(data)`、`run(data, None)`、`run(data, {'x': 1})` 三者结果完全相同。表连接是纯增量。
* `tables=` 缺失或表名写错会在 `run()` 第一行报错，错误信息里列出实际注入了哪些表。

### 5.3 常用形态速查

| 形态 | 写法 | 未命中 |
| --- | --- | --- |
| 取一列 | `$lookup($.k, 't', 'id', 'col')` | `null` |
| 取整行 | `$lookup($.k, 't', 'id')` | `undefined` |
| 1:N 取数组 | `$lookup($.k, 't', 'fk', 'col', 'strict', 'all')` | `[]` |
| 1:N 聚合 | `$sum($lookup($.k, 't', 'fk', 'amt', 'strict', 'all'))` | `0` |
| 复合键 | `$lookup([$.a, $.b], 't', ['a', 'b'], 'v')` | `null` |
| 区间/阶梯 | `$lookup($.region, 'rates', 'region', 'rate', 'strict', 'one', '$r.lo <= $l.amount and ($r.hi = null or $l.amount < $r.hi)')` | `null` |
| 宽松匹配 | 第 5 参 `'loose'`（键转字符串后比较） | 同上 |

`1:N 聚合`那一行在 2.2.3 里会在编译期被改写成索引侧的按列预聚合：`$sum($lookup($.k,'t','fk','amt','strict','all'))` 生成的是 `_i0.aggs(k,'amt','sum')`，而不是 `$sum(_i0.ga(k,'amt'))` 那种逐行累加。改写只发生在可证等价的形态上——策略必须是 `'all'`、不给第 7 参谓词、第 4 参给了列名；其余形态（`'one'`/`'first'`、带谓词、整行聚合）照旧走数组扫描，结果不变。`$count` / `$max` / `$min` / `$average` 同样适用。运行期手动入口是 `.aggs(键, 列, 种类)`（单键带缓存）与 `.agg(列, 种类)`（整桶）。

### 5.4 `output.where`：semi / anti join

只想筛行、不要右表字段时用 `where`——它作用在输入行上，且在行循环之前执行，被筛掉的行根本不会走 `$lookup`：

```python
"output": {
    "shape": "rows",
    # semi join：只留右表存在的行
    "where": "$exists($lookup($.cust, 'customers', 'id'))",
},
```

把 `$exists(...)` 换成 `$not($exists(...))` 就是 anti join。

### 5.5 `output.expand`：1:N 展开成多行

```python
"output": {"shape": "rows", "expand": "emails"}
```

`expand` 指定的字段必须是 `out.fields` 里已声明过的名字，且 `output.shape` 为 `list` / `rows`。该字段是数组时一行展开成 N 行（其余字段复制），空数组丢弃该行，非数组按单元素保留一行。

### 5.6 自己管理索引（可选）

产物里那套 `_tm` 也可以直接用，适合「一份右表被多个产物复用」的场景：

```python
specs = dcg.specs_of(schema)                    # 建索引的规格（编译期就能算出来）
tables = dcg.prepare(specs, {"customers": customers})   # 建索引 + 绑槽位，返回 schema-local 视图
print(tables["customers"].s0.gv(1, "region"))           # 'N'
```

`dcg.prepare(..., release=True)`（默认）会在建完索引后丢弃原始行（只留索引），右表很大时能省一大截内存；之后若还需要整行，用 `.gr()` / `.gar()`——它们从索引里的行副本取。若索引已经建好、只想绑表，用 `dcg.bind(specs, tables)`。

### 5.7 性能

独立基准 `evidence/join_bench.py` 覆盖右表 1 000 / 10 000 / 1 000 000 行 × 简单/复杂两类查询，由 GitHub Actions 的 `join-bench` job 跑出。下表是仓库保留的历史 CI 跑次（左表 50 000 行、Python 3.12.16、run `47089325232`，产物标记 2.4.0，`workflow_dispatch` + `full=true`，每项 3 次采样取中位数、采样段关 GC），**不是 2.6.3 的新鲜读数**；本树未携带该 artifact，若要宣称当前版本性能请按 §5.6 口径重新跑 CI。走 `dcg.generate` + `run(data, tables=...)` 的端到端中位数：

| 右表行数 | 简单（`simple_n1`） | 复杂（`chain2` / `composite_key` / `range_pred` / `agg1n`） |
|---|---|---|
| 1 000 | 14.837 ms（0.2967 µs/行） | 21.914 / 29.149 / 51.852 / 17.279 ms |
| 10 000 | 20.966 ms（0.4193 µs/行） | 28.614 / 38.360 / 51.713 / 17.582 ms |
| 1 000 000 | 37.104 ms（0.7421 µs/行） | 47.564 / 64.315 / 52.142 / 18.039 ms |

右表从 1e3 涨到 1e6（一千倍），简单连接只从 14.8 ms 涨到 37.1 ms——索引建一次、每次查找 O(1)，成本几乎全在左侧行循环。三档的差距要连着 `build_ms` 一起读：1e6 档建一次索引要 0.61–0.96 s（`range_pred` 例外，只 0.14 ms——它走区间谓词，不建全量索引），比跑一遍连接还贵，所以「右表大到一定程度后，索引该建一次复用」比「每次查询重建」重要得多（见 §5.6）。

`agg1n` 这一列是 1:N 预聚合：`$sum($lookup(...,'all'))` 在 2.2.3 里被编译成 `Index.aggs`（见 §5.3 末段），直接查索引里预聚合好的桶值，而不是先把整列取出来再逐行加。所以它现在和 `simple_n1` 同量级（三档 17.3 / 17.6 / 18.0 ms），而同一份数据走「不预聚合」的扫描路径要 85.8 / 95.6 / 309.2 ms——1e6 档差约 17×。`agg1n` 的桶宽由基准钉死在 50 行/键，三档一致，因此跨档可比。

完整表格（含 `runtime` 层直连 `dcg.table` 的对照、`us_per_row`、`build_ms`、两列内存、`fanout`、`agg1n_scan` 扫描基线）见 [验收报告.md](<验收报告.md>) §5.6。本地可复跑：

```bash
python -X utf8 evidence/join_bench.py --ci                            # CI 档（5 万行 × 1e3/1e4 右表）
python -X utf8 evidence/join_bench.py --ci --full --json join-bench.json   # 含 1e6 档
```


## 6. 能力边界（诚实清单）

| 能力 | 现状 | 证据 |
| --- | --- | --- |
| 深路径（expr / 反引号 / `value` 全侧） | ✅ 任意深度（`$.a.b.c.d` → `R['a']['b']['c']['d']`），不要求用嵌套 `fields` | `compile_expr` 实跑 / `tests/` |
| 批量 / 高阶 / 非确定函数 | ✅ 65 个（A 55 / B 7 / C 4，`$sort` 同属 A/B，去重 55+7+4−1=65） | §3.4、`examples/jx/12_funcs.jx` |
| 前向引用 / 依赖求值 | ✅ 声明顺序任意；计算按字段依赖拓扑序（同层按声明序 tie-break），输出仍按声明序；环在 build 期报 `SchemaError` | `tests/test_codegen_snapshot.py` |
| `before` / `after` / `trace` | ✅ 已接线（见 §4.1、§4.2） | 产物实跑 |
| `value` 路径的空段 | ✅ 冗余点号被容忍并归一（不是静默丢弃）：`"$..a"` / `"$.a."` / `"$.a..b"` 分别解析成 `("a",)` / `("a",)` / `("a","b")`，`expr` 侧同类写法被拒绝（`$..a` 报"不支持的路径形态"） | `dcg.validate` 实跑 |
| 反引号内联 Python | ⚠️ 任意 Python 执行，不是沙箱；build 期只 `ast.parse` 不执行 | `__import__("os").getcwd()` 通过编译 |
| `py{}` 多语句块 | ✅ 支持：语句序列定稿为 `run()` 之外的辅助函数；块内只读原始行、不参与字段依赖图 | DCG 接口实现细节文档 §3.8、`JSONata 语法.md` §15 |
| 运行期切换 shape | ❌ 不支持，要为不同形态分别 build 两个产物 | `output.shape` 编译期决定产物结构 |
| 数组元素重建 | ❌ schema 里不逐元素重建数组：列表由 `value`/`expr` 直接给出（§2.5） | 无额外声明键 |
| 类型化列输入（Cython） | 可选第二产物，不是默认；实测无稳定加速（13 项中位数 0.98×，见验收报告 §5.4） | `cython=True` 产物只多 `cdef object` 行，编译后只有「每行保留行容器再结构化输出」一类负载约 1.4× |
| 异构整篇文档（多段混排） | ❌ 一个 schema 只发一个行列表；要靠「多产物 + 一层组装」（单组列表文档可用 `out.fields.<组>` 写成 `type:"list"` + `fields` 表达） | 无顶层声明键可表达 |
| 非确定函数结果 | ⚠️ 每次运行不同（产物字节可复现）；证据需注入固定时钟/随机源 | `rt.CLOCK` / `rt.RANDOM` |
| `$eval` / 语法构造 | ❌ 永久拒绝，不降级（§3.4） | `Unsupported`，带位置的显式报错 |
| Registry 注册对象 | ⚠️ 只有模块级可导入的函数可用：lambda / 闭包 / 局部函数在 build 期报 `Unsupported`（产物按 qualname 导入，`<lambda>` 运行期必然失败；契约 §7.3 要求 build 期报错） | `strict_qualname` |
| `value` 侧动态下标 | ❌ `value: "$.xs[i]"` 非法（`SchemaError: value 路径下标非法`）；动态下标只属于表达式：`expr: "$.xs[i]"`（行内）或 `py{}` | `parse_value_path` |

已知表达式缺陷：0 条未修；`JSONata 语法.md` §19.1 的三条（`$.m[0]` 对 `null` 抛 `TypeError`、`$round(2.5)` 得 `2`、`$count('abc')` 得 undefined）由 §19.2 回归保护钉死，其中 `$.m[0]` 是设计内行为——required 字段一律裸链，要容错请声明 `optional: true`。

## 7. 公开 API 与仓库结构

### 7.1 公开 API

```python
dcg.__all__ == ["validate", "SchemaError", "generate", "build", "gen_name",
                "compile_expr", "Unsupported", "Registry",
                "Table", "prepare", "bind", "specs_of",
                "__version__"]      # 13 个（12 个契约符号 + __version__）
```

| 符号 | 签名 / 说明 |
| --- | --- |
| `validate(schema)` | 校验 + 规范化（返回深拷贝；路径转 tuple、`output` 补默认值） |
| `SchemaError` | `ValueError` 子类，带 `.path` / `.msg`，`str(e)` = `"<path>: <msg>"` |
| `generate(schema, *, cython=False, inline_optional=True, registry=None, mode="debug", strict_qualname=True)` | 返回产物源码；`mode` 可取 `raw` / `debug` / `release`（详见 [§7.4](#74-三档生成模式rawdebugrelease)）；`cython=True` 时同源 + `cdef object` 行（实测无稳定加速，验收报告 §5.4）；传 `registry=Registry` 才把 `$myfn` 发成 `_x(...)` 惰性分派；`strict_qualname=False` 关闭构建期 qualname 可导入性探测 |
| `build(schema, out_dir, *, name=None, overwrite=False, registry=None, mode="debug", strict_qualname=True)` | 落盘 `out_dir/gen/<name>.py`，返回 manifest；`mode` / `registry` / `strict_qualname` 与 `generate()` 同义，manifest 记录规范化后的 `mode` |
| `gen_name(schema)` | 产物名 = `schema["name"]`（无随机） |
| `compile_expr(src, *, loc_base=(1,1), registry=None)` | JSONata/反引号 → IR（纯函数） |
| `Unsupported` | 拒编译异常，`str()` 形如 `第 12 列: $sum 不可逐行编译（…）` |
| `Registry` | `fn(name, callable)` / `get(name)`，名字必须形如 `$myfn`；另有 `unregister` / `qualname` / `names` / `in` / `[]` / `len()`，共 8 个成员，完整说明见 [DCG 接口实现细节文档.md](<DCG 接口实现细节文档.md>) 的 `Registry` 一节 |
| `Table(rows, keep_rows=True)` | 表连接右表的运行期对象：`.index(key, mode='strict', strategy='one')` / `.range(key, hi, mode='strict', strategy='one')`（`hi` 必填，上界开放传 `None`）/ `.release()`；一般不用直接调，见 [§5](#5-表连接lookup) |
| `prepare(specs, tables, release=True)` | 按 `specs_of()` 的规格一次建好索引并返回按本次 schema 隔离的绑定视图；`s0/s1/…` 只存在于返回视图，不写回原始 `Table`。同一个 `Table` 可被并发用于多个 schema；视图槽位互不覆盖 |
| `bind(specs, tables)` | 只校验 + 绑表，不建索引（索引已建好时用）；返回的 schema-local 视图同样不写回原始 `Table` |
| `specs_of(schema, *, registry=None)` | schema 需要建索引的右表规格列表（按 `$lookup` 出现顺序，下标即槽位号） |

**返回值是生成器内部形态（路径段 tuple / 钩子二元组），不得回喂 `generate()` / `build()`；生成时请直接传原始 schema。详见接口文档 §2.4。**

### 7.2 目录结构

引擎只有这一个包，产物只依赖 `dcg.runtime`：

```text
dcg/                       引擎（零第三方依赖）
│  ├─ __init__.py             公开面 13 个符号 = 12 个契约符号 + __version__（见上表）
│  ├─ schema.py               validate / 规范化 / SchemaError
│  ├─ ir.py                   冻结的 IR 节点常量
│  ├─ codegen.py              schema → Python 源码（核心）
│  ├─ runtime.py              产物运行期 helpers（产物第一行 from dcg.runtime import *）
│  ├─ build.py                build() 落盘产物 + manifest（CLI: python -m dcg.build）
│  └─ jx/                     JSONata 前端
│     ├─ lexer.py / parser.py   词法 / 语法
│     ├─ compiler.py            AST → IR
│     ├─ paths.py               路径段解析
│     ├─ policy.py              函数能力表与可编译性策略（A/B/C 与永久拒绝）
│     └─ registry.py            $自定义函数注册表
```

生成产物第一行固定是对 `dcg.runtime` 的通配导入（零第三方依赖）：

```python
from dcg.runtime import *      # 产物第一行
```

### 7.3 分发形态：`py3-none-any` 的 wheel 里为什么躺着 4 个平台二进制

`dist/` 里那份 `py3-none-any` wheel 的 `WHEEL` 元数据写的是
`Root-Is-Purelib: true` 与 `Tag: py3-none-any`，但包内实际带了 4 个预编译的
可选加速后端：

| 文件 | 原始大小 | wheel 内（deflate 后） |
| --- | ---: | ---: |
| `dcg/_accel/_accel-macos-arm64.abi3.so` | 585,680 B | 249,397 B |
| `dcg/_accel/_accel-macos-x64.abi3.so` | 573,872 B | 257,148 B |
| `dcg/_accel/_accel.abi3.so`（Linux x64） | 621,592 B | 271,147 B |
| `dcg/_accel/_accel.pyd`（Windows x64） | 348,160 B | 163,831 B |
| 合计 | 2,129,304 B | ≈ 941,523 B |

**这是有意为之，不是打包失误**：`_accel` 是纯可选的，`import dcg` 与任何产物都不依赖它，缺失、平台不符或 `abi3` 版本不匹配时全部自动退回纯 Python，语义与字节级输出完全一致（见 §6 与接口文档 §3.10）；`Root-Is-Purelib: true` 让 `pip` 把它装进 `site-packages` 且不按平台过滤，二进制只是普通数据文件，由 `dcg/_accel/__init__.py` 自己按 `sys.platform` + `abi3` 选一个加载——代价是每次安装多带约 900 KB 冗余。

若将来要收紧，方向是拆平台 `platlib` wheel（需要 4 个产物、4 条 CI 上传路径和一套 `pip` 平台选择逻辑，收益只是体积）；在那之前，这个形态是已知且有意的，不要在发布检查里把它当缺陷。

**入库二进制凭什么算「同源」**：这 4 个文件由 `dcg/_accel/BUILD_INFO.json` 登记——一份 `source_fingerprint`（`Cargo.toml`、`Cargo.lock`、`build.rs` 与 `src/**/*.rs` 的路径+内容哈希折成一个 sha1）加每个产物自己的 `sha256`。`python build_accel.py --check` 就靠这个清单核对入库件，不需要 `cargo`/`rustc`，也不联网。入库的这批是在 2026-11-08（commit `a12cbd7`）构建的，当时的 `rustc` 版本没有记录在案，只有产物本身可核。

**「同源」不等于「字节相同」**：同一份源码、同一台机器、同一个 `rustc`（1.99.1）连续两次 `cargo build --release`，2026-11-22 实测 `_accel.dll` 两次都是 348,160 B，`sha256` 却差 24 字节——差异只在 PE 头（`TimeDateStamp` 与 Rich header），代码段一致。所以 CI 不再用「字节相等」当同源判据：字节不一致降级为 informational warning（打印 `fresh=` / `shipped=` 两个哈希供人核对），清单（`BUILD_INFO.json` 的源码指纹或产物 sha256）对不上才是硬失败。要判断某个入库件是否由当前源码构建，跑 `python build_accel.py --check`，不要拿 `git show HEAD:… | sha256sum` 和一次本地构建的哈希直接对拍。

### 7.4 三档生成模式（raw/debug/release）

`generate()` / `build()` 现在提供 keyword-only 的 `mode`：`"raw"`、`"debug"`（默认）和 `"release"`。
它们按调试可读性与运行时优化程度依次递增：

| mode | 定位 | 产物形态 |
| --- | --- | --- |
| `raw` | 调试优先、最保守 | 保留运算/函数 helper 调用；关闭常量折叠、表达式 CSE、跨字段共享、高阶推导式和 stream-fold，便于逐步追踪 |
| `debug` | 默认保守 | 保留 `_g=globals()`/局部 helper 绑定；对可证明安全的表达式做既有内联 |
| `release` | 高度优化 | 去掉运行时调试绑定，并信任 schema 声明类型（包括 optional） |

```python
generate(schema)                         # mode="debug"
generate(schema, mode="raw")             # 调试/定位问题
generate(schema, mode="release")         # 发布形态
build(schema, out_dir, mode="release")   # manifest["mode"] == "release"
python -m dcg.build schema.json -o out --mode release
```

`mode="raw"` 会保留运算和函数 helper，即使它们有可证明的 Python 等价式；也不做常量折叠或跨字段表达式共享。路径读取、容器构造和必要的安全守卫仍会按语义发射，并非未经编译的原始 IR。raw 与 `debug` 的运行结果应保持一致，但源码更接近运行时 helper 路径。`release` 需要输入遵守 schema 声明，否则裸运算可能抛出 Python 原生异常。

#### 三档模式的产物差异

默认 `mode="debug"`；需要发布优化时显式选择 `mode="release"`。manifest 记录规范化后的 `mode`，便于审计构建来源。

CLI 使用 `--mode {raw,debug,release}`。

下面对三档模式的详细产物差异作对照：

模式只改产物**形态**，不改任何 JSONata 语义：debug 形态好调试（helper 调用一行一行对上语义），release 形态好跑（少一次查找、少一次调用）。

```text
generate(schema, mode="release")         # 拿源码
build(schema, out_dir, mode="release")    # 落盘 + manifest["mode"] == "release"
python -m dcg.build schema.json -o out --mode release  # CLI
```

**开与不开的产物差异**（同一个 schema）：

| 位置 | `mode="debug"`（默认） | `mode="release"` |
| --- | --- | --- |
| helper 局部绑定 | 行首 `_g=globals()` + 每个用到的 helper 各绑一次（`_gt=_g['_gt']`），之后走 `LOAD_FAST` | **整段不发**：`run()` 里第一次出现就是 `_gt(...)`，走模块全局 |
| 类型可证的算子 | 裸运算符 / 内建（`a+b`、`s.upper()`） | 同左——往内联方向更激进的是 optional 字段（下行），必填字段这一层与开关无关 |
| `optional` 字段按声明类型算 | 一律当「不可证」，走 helper | 声明 `type:"str"` 的 optional 字段也直接发 `s.upper()`；`undefined` 真进了这条路径就抛原生 `AttributeError`，而不是返回 `undefined` |
| `type: any` 字段 | helper（`_ad` / `_S` / …） | helper，不变 |
| `$sum` / `$average` / `$max` / `$min` | 元素类型可证时发内建（`sum(...)` / `max(...)` / `min(...)`），否则 helper（`_ACC` Rust 加速 + 24 元素阈值） | 同左——判据按元素类型，开关只改变「哪些字段类型算可证」，不改变这条判据 |
| `$string` 实参可证为整数 | `str(x)` | 同左 |
| `$trim` | helper `_tm` | 同左——`_WS_RE` 不在 `runtime.__all__`，且 `" ".join(s.split())` 与 `_tm` 不等价（`'　a　b'` 这类全角空白），所以永不内联 |
| `$map` / `$filter` / `$reduce` / `$each` / `$sift` / `$sort`（带比较器）等高阶 | 回调 / helper | 不变（推导式优化与开关正交） |

**模式与 `inline_optional` 彼此正交**：`mode` 只切换 raw/debug/release 产物形态（并在
release 中信任声明类型），`inline_optional` 只决定 optional 的 undefined 守卫
发成 `is _U` 还是 `is_u(...)`。因此 `generate(..., mode="release",
inline_optional=False)` 仍是无 `_g` 的 release 产物，但保留 `is_u(...)` 守卫；
`mode` 不会偷偷改写 caller 传入的 `inline_optional`。`build()` 和 CLI
支持 `mode`（CLI 为 `--mode {raw,debug,release}`），不能通过它们单独切换
`inline_optional`；需要该守卫选择时请直接调用 `generate()`。

**前置条件（必须说清楚）**：release 形态信任 schema 里声明的 `type`，**包括 optional 字段的声明**。声明 `type:"int64"` 的列里真的出现 `"abc"` 时，裸内建会抛 Python 原生异常（`math.floor("abc")` → `TypeError`）；声明 `type:"str"` 的 optional 字段为空时，`s.upper()` 抛 `AttributeError`。而 helper 形态在这两种情况下都返回 `undefined`。也就是说**debug 形态永远安全，release 要求数据守约**。要严格守住 undefined 语义，请使用 `mode="debug"`；把可能违约的字段声明成 `any` 可以救回一部分（`any` 照旧走 helper），但声明 `optional` 不再能当挡箭牌。

**收益方向**：省掉的是 `_g` 那一行和行首绑定语句——属于「产物更短、启动更快、每行少几条语句」。量级参考 [DCG 接口实现细节文档.md](<DCG 接口实现细节文档.md>) §4.2 的 helper 局部绑定实测（CPython 3.13 每次调用约 8.2 ns，74.0 → 65.8 ns），端到端约 1%，落在噪声内；因此本节**不给新性能数字**，端到端口径仍以 `evidence/perf_protocol.json` 与验收报告 §5 为准。

**兼容承诺**：默认 `mode="debug"`，因此**现有产物逐字节不变**（默认 debug 时产物文本与旧版完全相同），manifest 记录 `mode`；升级后调用点只需在需要发布优化时显式选择 `mode="release"`。唯一例外是同批修掉的 `$string` 缺陷（见 §2.7）：`type:"float64"` 字段上的 `$string` 旧产出发裸 `str(x)`（`2.0` → `'2.0'`），修后发 `_S(x)`（`2.0` → `'2'`，与 JSONata 语义一致）——这是**修 bug**，不是开关带来的形态变化；仓库内四份样例产物都不含 `$string`，因此入库产物文件本身不变。`build()` 的 `mode` 与 `generate()` 同名同义，CLI 支持 `--mode`。

## 8. 验证结果与剩余边界

| 验证 | 结果 |
| --- | --- |
| 全量测试 `python -X utf8 -m pytest tests/ -p no:cacheprovider` | 全部通过（规模与结果只登记在 `验收报告.md` §3.1，本文不复述） |
| JSONata 语料（`examples/jx/*.jx`） | 268 条，逐条真实执行（解析/执行层 `tests/jx_corpus.py`） |
| 冻结 conformance（`tests/fixtures/conformance.json`） | 50/50 编译、3/3 拒绝 |
| 静态验收门禁 `python evidence/accept.py` | 17 PASS / 0 FAIL / 0 SKIP（没有 C 编译器、或装了 C 编译器但没装 Cython 包时 16 PASS / 0 FAIL / 1 SKIP，不阻塞；CI 属后者） |
| 本地自检 `python -X utf8 evidence/selfcheck.py` | 一条命令串起「文档/契约测试 → `accept.py` 门禁 → 语料 ↔ `jsonata-python` 对拍」；`--full` 追加整库 pytest，`--strict-oracle` 把未登记的对拍差异升级为 FAIL。对拍只统计两边都真能算出值的行，未支持的语料、官方实现自己抛错的行、DCG 独有的反引号扩展都记 SKIP 并报数 |
| 计时性能（比值 vs 手写参照） | 不作为门禁（比值随机器负载波动，远大于门禁应有的确定性）；数据由 `evidence/bench_run.py` 复跑产生（100 000 行 × 每项 5 遍 trimmed mean；整组连跑 3 次取比值中位数），[验收报告.md](<验收报告.md>) §5 引用同一份 `evidence/perf_protocol.json`。确定性约束（`compile()` 恰 1 次、同 schema 字节相同、Cython 同源、九条零冗余）由上述门禁与测试承担 |

上表的性能数值只取自 GitHub Actions 的 `benchmark` workflow（`.github/workflows/benchmark.yml`，`ubuntu-latest` / Python 3.13）。完整历史协议快照 `evidence/perf_protocol.json` 是 run `47855774059` 的原 artifact（`generated_at` = `2026-12-07T15:36:16+0000`，Linux / CPython 3.13.18）；2.6.3 commit `df7b62a` 的新跑次 `51800082221` 也已成功，公开摘要的 13 项比值见 [验收报告.md](<验收报告.md>) §5.1.2。由于该 artifact 匿名下载返回 HTTP 401，仓库未用摘要伪造新协议 JSON。单机跑 `evidence/bench_run.py` 仅作开发自查（`provenance.source` = `local-provisional`）。口径与本机噪声底见 [evidence/perf_methodology.md](<evidence/perf_methodology.md>) §5。

2.6.2 的三项改动都是**产物形态层面**的，不新增开关、默认行为对既有 schema 逐字节可预期：(1) 高阶内联从 `$map`/`$filter`/`$reduce` 扩到 `$each`/`$sift`/`$groupby`——三者运行期产物都是容器，没法发推导式，改成语句级 `for` 循环逐元素追加（`lambda` 体是表达式位置，其中不再做语句级内联，嵌套时自然回退 helper，产物正确性优先）；(2) `$sort` 比较器快路径：比较器是严格「取右」谓词且数组不超过 `_SO_FAST_N = 2048` 时走 `sorted(key=cmp_to_key(...))`，每次比较顺带做严格性自检，非布尔返回或非严格序整趟回退归并（`dcg/runtime.py` 上记录的 41 轮配对试验：N=200 快 1.21×、N=2000 快 1.08×，N≈10000 归零）；(3) `dict` 形状下命中「`optional` + 多段路径」的列不再展成内联 `_ix_get(_ix_get(...))` 链，改提成语句级 `for` + `try/except`（`IndexError`/`KeyError` 直接落 `None`，`TypeError` 分支回退 `_ix_get` 再判 `_U`，语义不变），本机 A/B 微基准 0.2543 → 0.1542 µs/行（1.649×），且这一版只有 `optwide_hit` 一个 fixture 的产物发生变化。**协议口径读数已回填**：2.6.2 的 `benchmark` workflow run `47855774059` 已把第 (3) 项的协议倍数从 1.58× 压到 **1.14×**（−27.8%），同一次跑次里 `hires_reduce` 由 1.43× 收到 **1.31×**（2.6.1 的守卫式内联在 2.6.2 树上复现）、第 13 项 `order_pipeline` 为 **1.55×**；13 项完整读数与逐项归因见 [验收报告.md](<验收报告.md>) §5.1。第 (1)(2) 项不改变任何 fixture 的产物形态，所以在协议里表现为同档噪声内平移（`hires_sort` 1.24×、`hires_map` 1.23×、`hires_filter` 1.25×）。

2.6.3 是**小版本**：一项产物形态收窄、一批数值/布尔边界修复，并新增 `raw` / `debug` / `release` 三档生成模式。具名 `object` 行里所有字段值都能证明非 undefined 时改发字典字面量 `{'k': v}`，不再走「配对表 → `_ob([...])`」；CI benchmark run `51800082221` 对 `order_pipeline` 的公开摘要为 **1.41×**（摘要值，不作精确归因；完整 13 项见验收报告 §5.1.2）。模式默认 `debug`；`raw` 更利于源码定位，`release` 用于显式选择高度优化产物，具体差异与 release 的 schema 类型前置条件见 §7.4。修复侧（验收报告 §2.2）：`/`、`%` 除零不再抛 `ZeroDivisionError`，溢出字面量不再产出裸 `inf`，`$floor`/`$ceil` 遇非有限数给 undefined，`$formatNumber` 遇 ±Inf/NaN 不再死循环、`1e21` 级大数分组正确，`$round(x,0)` 对 `1e21` 级大数不再掉精度，`and`/`or` 两侧可证布尔时返回布尔。

仍存在的边界见 §6 的完整清单（那里逐条给出现状与证据），本节不再复述。

发现新边界的流程：先按 [DCG 接口实现细节文档.md](<DCG 接口实现细节文档.md>) 判断是否属于设计边界，再登记，不静默调和。

---

## 附录 A：逐项样例（每个特性、每个取值各一份）

本附录对 `input` / `output` / `out` 的每个键、每个取值各给一份 schema、真实产物与运行结果，均可用 §0 的 `dcg.generate()` 复现；完整链路见 `python -X utf8 examples/readme_complex.py`。

### A.1 顶层四键

`name` / `input` / `output` / `out` 四键的含义、必填性与规范形态见 §2 的顶层键表；`input` 目前只有 `source` 一个键，`output` 只认 `shape` / `before` / `after` / `trace` / `where` / `expand` 六键（其它键一律未知键报错；`where` 与 `expand` 见 §5.4 / §5.5），`out` 必须是 `{"type": "object", "fields": {...}}`。

### A.2 `input.source`：五个取值

`source` 是一条从 `$` 出发的路径，决定从入参的哪个位置取到行集合。规范化结果是一个
段元组：标识符段 → 字符串，数字段 → 整数（是下标，不是键名）。

**① 缺省（等于 `"$"`）——整份输入就是行集合**

```json
{"name": "in0", "input": {"source": "$"}, "output": {"shape": "list"},
 "out": {"type": "object", "fields": {"n": {"type": "int64", "value": "$.0"}}}}
```

```python
# dcg: DOC_IN0
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run([[1], [2]])   # -> [[1], [2]]；没有 input.source 时连 _d= 那行都不会生成
```

**② `"$.index"`——从字典的一个键下取行集合**

```python
# dcg: DOC_IN1
def run(_d,tables=None):
 _d=_d['index']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run({"index": [[1], [2]]})   # -> [[1], [2]]
```

**③ `"$.data.0.rows"`——数字段是整数下标**

```python
# dcg: DOC_IN2
def run(_d,tables=None):
 _d=_d['data'][0]['rows']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run({"data": [{"rows": [[1], [2]]}]})   # -> [[1], [2]]；产物里是 [0] 不是 ['0']
```

**④ `"$['x y'].k"`——方括号 + 引号段，可以写标识符写不了的键**

```python
# dcg: DOC_IN3
def run(_d,tables=None):
 _d=_d['x y']['k']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

```python
run({"x y": {"k": [[1], [2]]}})   # -> [[1], [2]]；引号段写在 source 里，产物落到同一个键
```

**⑤ 缺键的行为**：`input.source` 是裸下标取（`_d=_d['a']['b']`），缺键直接
`KeyError: 'a'` —— 它是 schema 声明的固定结构，不是逐行数据，不做 undefined 处理。

### A.3 `output.shape`：四个取值 + 缺省

四个 `shape` 的返回形态与实跑结果见 §4 的表。`"rows"` 的完整产物：

```python
# dcg: DOC_SHAPE_ROWS
def run(_d,tables=None):
 return [{'sku':r['sku'],'n':r['n']} for r in _d]
```

零行输入的差别（同一份 schema，喂 `[]`）：

| `shape` | 结果 |
|---|---|
| `list` / `rows` | `[]` |
| `dict` | `{'sku': [], 'n': []}` |
| `index` | `{}` |

> 单字段 + `dict`/`rows` 时产物会走「整行直接当值」的简化：`_c(R['n'])` + `return {'v':_o}`。

### A.4 `output.before`：数据级前处理（六种写法）

`before` 在字段取值之前对「经 `input.source` 定位后的全量数据」求值一次，返回值替换
入参。产物里是一行 `_d=_hb((lambda D:...)(_d))`。

**① JSONata 路径**

```json
{"input": {"source": "$"}, "output": {"shape": "list", "before": "= $.rows"},
 "out": {"type": "object", "fields": {"n": {"type": "int64", "value": "$.n"}}}}
```

```python
# dcg: DOC_BEFORE_PATH
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _hb=_g['_hb']
 _ix_get=_g['_ix_get']
 _d=_hb((lambda D:_ix_get(D,'rows'))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _o
```

```python
run({"rows": [{"n": 1}, {"n": 2}]})   # -> [[1], [2]]
```

**② JSONata 高阶函数（排序）**

```python
# dcg: DOC_BEFORE_SORT
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _gt=_g['_gt']
 _hb=_g['_hb']
 _so=_g['_so']
 _d=_hb((lambda D:_so(D,lambda a,b:_gt(a,b)))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R])
 return _o
```

```python
run([3, 1, 2])   # -> [[1], [2], [3]]
```

> 比较器返回真表示「`$a` 应排在 `$b` 之后」，所以 `$a > $b` 是升序。

**③ 反引号段（整份数据交给 Python）**

```python
# dcg: DOC_BEFORE_PY
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _hb=_g['_hb']
 _d=_hb((lambda D:[r for r in D if r['n'] > 1])(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _o
```

```python
run([{"n": 1}, {"n": 2}, {"n": 3}])   # -> [[2], [3]]
```

段内的 `$` 就是整份数据本身（`before` 语境下不是当前行，此时还没有「行」）。

**④ `py{}` 多语句块，块内用 `$.rows`**

```python
# dcg: DOC_BEFORE_PYBLOCK
from dcg.runtime import *
def _py0(_p0):
 __jx_0_rows = [r for r in _p0 if r[0] > 1]
 return __jx_0_rows
_g=globals()
def run(_d,tables=None):
 _hb=_g['_hb']
 _d=_hb((lambda D:_py0(D['rows']))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

数据必须是 `{"rows": [[1], [2], [3]]}` 这种形状 → `[[2], [3]]`。

**⑤ `py{}` 里写裸 `$`（= 全量数据本身）**

```python
# dcg: DOC_BEFORE_PYBLOCK_DOLLAR
from dcg.runtime import *
def _py0(_p0):
 __jx_0_rows = [r for r in _p0 if r[0] > 1]
 return __jx_0_rows
_g=globals()
def run(_d,tables=None):
 _hb=_g['_hb']
 _d=_hb((lambda D:_py0(D))(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _o
```

`run([[1], [2], [3]])` → `[[2], [3]]`；`$` 走了形参 `_p0`，所以调用处传的是 `D` 本身。

**⑥ 外部函数 `"@pkg.mod.fn"`**：产物头部会长出 `import importlib as _il` 与解析函数 `_sh`，以及 `_hq0='mycode.prep'` / `_h0=_sh(_hq0)` 两行；`_sh` 的完整实现与解析规则见 §4.1.5（qualname 从长到短试模块地址，支持 `pkg.mod.Class.method`）。

### A.5 `output.after`：数据级后处理（四种写法）

`after` 在形状组装之后对整份结果求值一次，返回值就是 `run()` 的返回值。

**① JSONata 对象：再包一层**

```python
# dcg: DOC_AFTER_OBJ
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _ct=_g['_ct']
 _ha=_g['_ha']
 _ob=_g['_ob']
 _d=_d['rows']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _ha((lambda D:_ob([('n',_ct(D)),('rows',D)]))(_o))
```

```python
run({"rows": [{"n": 1}, {"n": 2}]})   # -> {'n': 2, 'rows': [[1], [2]]}
```

**② 反引号段：整份结果交给标准库**

```python
# dcg: DOC_AFTER_PY
from dcg.runtime import *
import json
_g=globals()
def run(_d,tables=None):
 _ha=_g['_ha']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _ha((lambda D:json.dumps(D))(_o))
```

产物头部会自动补 `import json`（安全模块白名单里的模块按需前置）。

**③ `py{}`：加工整份结果**

```python
# dcg: DOC_AFTER_PYBLOCK
from dcg.runtime import *
def _py0(_p0):
 __jx_0_col = [r[0] * 100 for r in _p0]
 return __jx_0_col
_g=globals()
def run(_d,tables=None):
 _ha=_g['_ha']
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _ha((lambda D:_py0(D))(_o))
```

```python
run([{"n": 1}, {"n": 2}])   # -> [100, 200]
```

**④ `dict` 形状下数行数要写 `$count($.v)`**

`dict` 形状下 `$count($)` 数的是列数，要数行数就取某一列：

```python
# dcg: DOC_AFTER_DICT
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _ct=_g['_ct']
 _ha=_g['_ha']
 _ix_get=_g['_ix_get']
 _ob=_g['_ob']
 _d=_d['batch']['rows']
 return _ha((lambda D:_ob([('rows',_ct(_ix_get(D,'v'))),('col',D)]))({'v':[r[0] for r in _d],'w':[r[1] for r in _d]}))
```

```python
run({"batch": {"rows": [[3, 30], [1, 10], [2, 20]]}})
# -> {'rows': 3, 'col': {'v': [3, 1, 2], 'w': [30, 10, 20]}}
```

### A.6 `before` + `after` 共存

顺序固定：**`before` → 行循环 → `shape` 组装 → `after`**，各只求值一次。

```python
# dcg: DOC_BEFORE_AFTER
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _ct=_g['_ct']
 _ha=_g['_ha']
 _hb=_g['_hb']
 _ob=_g['_ob']
 _d=_hb((lambda D:[r for r in D if r[0] > 1])(_d))
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R[0]])
 return _ha((lambda D:_ob([('n',_ct(D))]))(_o))
```

```python
run([[1, 0], [2, 0], [3, 0]])   # -> {'n': 2}
```

### A.7 `output.trace`：两个取值

`trace=true` 时 `generate()` 的产物**逐字节不变**，只有 `build()` 额外写一个 `<name>.trace.py`（见 §4.2）。该调试产物的形态：

```python
# dcg: DOC_TRACE
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([1])
 return _o
```

manifest 里会多出 `trace_artifact`：

```python
{"name": "t", "schema_sha1": "310d2cc2...", "artifact": "build/gen/t.py",
 "trace_artifact": "build/gen/t.trace.py", "cython": false}
```

### A.8 `out.fields`：每个键、每个取值

#### A.8.1 `type`：八种声明

八种 `type` 各自的产物片段与结果见 §2.7 的表。补两点：单字段 `shape="rows"` 时产物是 `_c(R['v'])` 这种直取（不需要 runtime helper），八种都是如此；**`type` 是声明不是转换**，声明成 `int64` 但数据里是字符串时原样放进去，要转换请显式写 `expr`（见 §2.2）。

#### A.8.2 `value` / `const` / `expr`：三选一

三键的含义与举例见 §2.1 的表；`const` 是编译期常量，产物里直接是字面量、零 runtime 依赖。恰好给一个，给两个或一个都不给都是 `SchemaError`。

`expr` 的例子（`qty` 被后面三个字段引用，于是落成局部名复用）：

```json
{"name": "c2", "out": {"type": "object", "fields": {
  "qty":    {"type": "int64", "value": "$.qty"},
  "amount": {"type": "float64", "expr": "qty * $.price"},
  "big":    {"type": "bool", "expr": "qty > 1"},
  "label":  {"type": "str", "expr": "$string(qty) & '-item'"}}},
 "output": {"shape": "list"}}
```

```python
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  qty=R['qty']
  _c([qty,_ml(qty,R['price']),(qty>1),(str(qty)+'-item')])
 return _o
```

```python
run([{"qty": 2, "price": 3.5}])   # -> [[2, 7.0, True, '2-item']]
```

#### A.8.3 `optional`：取值组合与产物

五档声明（都不写 / `optional` + 具体 `type` / `optional` + `any` / `optional`+`default` / 只有 `default`）各自的行为与产物见 §2.3 的四档表与 §2.7 的对照，下面是其中最常用的一档的可跑产物：

```python
# dcg: DOC_OPTIONAL
from dcg.runtime import *
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _t1=R.get('a',_U)
  a=None if _t1 is _U else _t1
  _c([a])
 return _o
```

```python
run([{"a": 1}, {}])   # -> [[1], [None]]
```

`declared optional` + `default` 时不再生成 `None` 分支：`run([{"a": 1}, {}])` → `[[1], [0]]`。

#### A.8.4 `fields`：两种嵌套

外层 `type:"object"` 得到具名 dict（`{'x':R['a'],'y':1}`），外层 `type:"list"` 得到位置行（列表，undefined 落 `None` 保位）；作用域规则见 §2.4。两种各一例：

```json
{"outer": {"type": "object", "fields": {
   "x": {"type": "int64", "value": "$.a"}, "y": {"type": "int64", "const": 1}}}}
# run([{"a": 5}]) -> [[{'x': 5, 'y': 1}]]

{"pair": {"type": "list", "fields": {
   "s": {"type": "str", "value": "$.0"},
   "a": {"type": "int64", "optional": true, "value": "$.1"}}}}
# run([["x", 1], ["y"]]) -> [[['x', 1]], [['y', None]]]
```

位置行里字段全可证时产物直接发列表字面量（`[R[0],R[1]]`），有可选/可能 undefined 的才发
`_rl([...])` 把 undefined 落成 `None`。

#### A.8.5 `aggregate`：两个取值（`dict` 下是列容器，其它形状构建期报错）

| 值 | 含义 | 例子 |
|---|---|---|
| 不写 | 该 object 字段是一列具名行 | `{'sku': [...], 'item': [{'s':'A','n':1}, ...]}` |
| `true` | `dict`：逐子键拆成子键列（列容器）；`list`/`index`/`rows`：构建期 `SchemaError`，不静默失效（行式容器没有列的位置） | `{'sku': [...], 'stat': {'n': [1, 2]}}` |

```python
# dcg: DOC_AGG_PLAIN
def run(_d,tables=None):
 return {'sku':[r['sku'] for r in _d],'item':[{'s':r['sku'],'n':r['n']} for r in _d]}
```

```python
run([{"sku": "A", "n": 1}, {"sku": "B", "n": 2}])
# -> {'sku': ['A', 'B'], 'item': [{'s': 'A', 'n': 1}, {'s': 'B', 'n': 2}]}
```

加上 `"aggregate": true`（把 `item` 改名 `stat`，只留一个子键 `n`）：

```json
{"name": "agg_on", "output": {"shape": "dict"},
 "out": {"type": "object", "fields": {
   "sku":  {"type": "str", "value": "$.sku"},
   "stat": {"type": "object", "aggregate": true, "fields": {
              "n": {"type": "int64", "value": "$.n"}}}}}
```

```python
# dcg: DOC_AGG_ON
def run(_d,tables=None):
 return {'sku':[r['sku'] for r in _d],'stat':{'n':[r['n'] for r in _d]}}
```

```python
# -> {'sku': ['A', 'B'], 'stat': {'n': [1, 2]}}
```

#### A.8.6 字段名：三个约束

| 约束 | 例子 | 报错 |
|---|---|---|
| 必须是合法标识符 | `{"a-b": ...}` | `out.fields: 必须是 [A-Za-z_][A-Za-z0-9_]*` |
| 不能是保留名 | `rows`/`row`/`r`/`out`/`ap`/`_` | `out.fields: 字段名 'rows' 与生成码内建名冲突，请改名` |
| 不能以下划线开头 | `{"_x": ...}` | 同上 |

### A.9 `generate()` 的三个关键字参数

`cython=True`：产物多出 `cdef object` 声明，剥掉这些行后与纯 Python 产物**逐字节相同**，编译成 C 扩展后无可测量稳定加速（中位数 0.98×，仅行容器负载约 1.4×，见验收报告 §5.4）。`inline_optional=False`：optional 守卫写成 `is_u(...)` 调用，而不是 `is _U`。`mode="release"`：发 release 形态——不发行首 `_g=globals()` 与 helper 局部绑定，并把 optional 字段也按声明的 `type` 判可证（裸运算/内建调用因此多出来）；它只改产物形态、不改语义，但要求运行期数据遵守 schema 声明的 `type`（详见 [§7.4](#74-三档生成模式rawdebugrelease)）。默认 `mode="debug"`，此时产物与旧版逐字节相同。三者签名见 §7.1。

```python
# dcg: DOC_CYTHON
def run(_d,tables=None):
 _o=[]
 _c=_o.append
 for R in _d:
  _c([R['n']])
 return _o
```

```python
# dcg: DOC_INLINE_OPT_OFF
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 is_u=_g['is_u']
 _o=[]
 _c=_o.append
 for R in _d:
  _t1=R.get('a',_U)
  a=None if is_u(_t1) else _t1
  _c([a])
 return _o
```

### A.10 不合格写法一览（全是 `SchemaError`，都带 `path`）

```
{"output": {"shape": "table"}}   -> output.shape: 必须是 ('list', 'dict', 'index', 'rows') 之一，得到 'table'
{"output": {"before": true}}     -> output.before: before 不接受布尔值：它是「整体数据 → 新数据」的转换钩子
{"output": {"before": "@f"}}     -> output.before: 外部函数必须是 "@pkg.mod.fn" 形式，得到 '@f'
{"output": {"after": "= "}}      -> output.after: "=" 之后缺少表达式，得到 '= '
{"output": {"foo": 1}}           -> output: 未知键: foo
{"input": {"datas": "$.index"}}  -> input: 未知键: datas
{"input": {"source": "index"}}   -> input.source: value 必须是 "$" 开头的路径（如 "$.a.b"），得到 'index'
字段名 "rows"                     -> out.fields: 字段名 'rows' 与生成码内建名冲突，请改名
字段名 "items"                    -> out.fields.t: 未知键: items
{"type":"list","fields":{} }     -> out.fields.<f>.fields: fields 不能为空
value 和 const 同时给             -> out.fields.a: value/const/expr 必须恰好提供一个（给了 2 个: value、const）
value/const/expr 一个都不给       -> out.fields.a: value/const/expr 必须恰好提供一个（一个都没给）
default 与 fields 共存            -> out.fields.o.default: 结构字段（fields）不能设 default
aggregate 用在 list 上            -> out.fields.o.aggregate: aggregate 只能用在 type 为 "object" 的字段上
before 里引用了不存在的裸名        -> out.fields: 裸名 'sku' 不是本次 schema 声明的字段；已声明: ['v']
name 不合法                       -> name: 必须是 [A-Za-z_][A-Za-z0-9_]*，得到 'bad name'
缺 out                           -> out: 缺少必填键
```

### A.11 组合样例：把开关全打开

**① 五开关全开**（`input.source` + `shape` + `before` + `after` + `trace`）

```python
# dcg: DOC_ALL5
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _ct=_g['_ct']
 _gt=_g['_gt']
 _ha=_g['_ha']
 _hb=_g['_hb']
 _ix_get=_g['_ix_get']
 _ob=_g['_ob']
 _so=_g['_so']
 _d=_d['batch']['rows']
 _d=_hb((lambda D:_so(D,lambda a,b:_gt(a[0],b[0])))(_d))
 return _ha((lambda D:_ob([('rows',_ct(_ix_get(D,'v'))),('col',D)]))({'v':[r[0] for r in _d],'w':[r[1] for r in _d]}))
```

```python
run({"batch": {"rows": [[3, 30], [1, 10], [2, 20]]}})
# -> {'rows': 3, 'col': {'v': [1, 2, 3], 'w': [10, 20, 30]}}
```

四步在产物里依次可见：`_d=_d['batch']['rows']`（定位）→ `_hb(lambda D:...)`（before 排序，钩子包一层）→
行循环被单行推导吸收 → `_ha((lambda D:...)`（shape 组装后再 after，钩子收尾）。

**② `rows` 形状 + `before` 筛行 + `after` 加工**

```python
# dcg: DOC_COMBO2
from dcg.runtime import *
_g=globals()
def run(_d,tables=None):
 _ct=_g['_ct']
 _ha=_g['_ha']
 _hb=_g['_hb']
 _ob=_g['_ob']
 _d=_hb((lambda D:[r for r in D if r['qty'] > 0])(_d))
 return _ha((lambda D:_ob([('count',_ct(D)),('items',D)]))([{'sku':r['sku'],'qty':r['qty']} for r in _d]))
```

```python
run([{"sku": "A", "qty": 2}, {"sku": "B", "qty": 0}])
# -> {'count': 1, 'items': [{'sku': 'A', 'qty': 2}]}
```

**③ 位置行 + 列的 `aggregate` + `input.source`**

完整例子见 [examples/readme_complex.py](examples/readme_complex.py)（`flights` 与 `stats` 的对照）。
