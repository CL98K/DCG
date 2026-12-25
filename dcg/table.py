# -*- coding: utf-8 -*-
"""DCG 表连接运行时（2.2.3）：``Table`` / ``Index`` / ``RangeIndex``。

右表在运行时注入（``run(data, tables=...)``）。索引在 ``prepare`` / ``bind``
阶段**一次性**建好，产物里只剩槽位访问（``_t["customers"].s0``），运行期不再
判断模式或策略。设计见 ``DCG Join 能力设计.md``。

用法::

    t = dcg.Table(customers)                 # 一份行数据
    t.index(key="id", mode="strict", strategy="one")
    t.index(key="region", mode="loose", strategy="all")
    out = run(orders, {"customers": t})      # 或先 dcg.prepare(schema, {...})

索引只存 Table 内部冻结快照的行引用；输入内置容器在构造时复制并冻结，列不建索引，探测拿到行后按行形态取列。

行形态（``Table`` 直接接受三种输入）
--------------------------------

* **dict 行** ``[{"id": 1, "name": "Ada"}, ...]``：``columns is None``，
  取列就是 ``row.get(col)``（旧口径，逐字未变）。
* **CSV 形状** ``[["id", "name"], [[1, "Ada"], [2, "Bob"]]]``：首元素是列标题
  （``str`` 数组），第二层是数据行（每行一个数组）。此时 ``t.columns`` 是列标题
  元组、``t.rows`` **就是**数据行数组本体（元素同一性保持：``t.rows[0] is
  传入的那行 list``），取列按「列名 → 下标 → ``row[i]``」**按位置**取值，
  任何地方都**不**把 list 行复制成 dict。
* **``Table`` 实例**：直接复用它的行与列标题。

判别是确定性的，按顺序：

1. 行序列为空 → dict 形态（0 行；无法也无需判别列名）。
2. 首元素是 ``dict`` → dict 形态；其余元素必须都是 ``dict``，否则报错。
3. 首元素是 ``list``/``tuple`` → **只**按 CSV 形状解读，且必须同时满足
   ``len(rows) == 2``、``rows[0]`` 是 ``list``/``tuple`` 且元素全为 ``str`` 且无重复、
   ``rows[1]`` 是 ``list``/``tuple`` 且元素全为 ``list``/``tuple``（可为空）、
   每个数据行的长度等于列数。任一条不满足就**报错并给出正确写法**。
4. 其余类型 → 报错。

歧义形态 ``[[1, 2], [3, 4]]``（「两行两列的无名列数据」还是「title=[1,2] +
rows=[3,4]」）**不猜**：一律按第 3 条报错，文案给出 ``[["a","b"], [[1,2],[3,4]]]``。

列数不符**不静默补** ``None``：静默补齐会让后续 join 结果错得无声无息，直接报错。
"""
from bisect import bisect_right
from types import MappingProxyType
from threading import Condition, RLock

from .runtime import UNDEF as _U
from .runtime import _av as _av
from .runtime import _ct as _ct
from .runtime import _mn as _mn
from .runtime import _mx as _mx
from .runtime import _sm as _sm
from .value_shapes import _FrozenList
from .value_shapes import freeze_value as _freeze_value

__all__ = ["Table", "Index", "RangeIndex", "prepare", "bind"]

#: `all` 策略未命中的返回值（空元组，只读；生成代码里绑成局部名）
_EMPTY = ()
#: 区间索引里「上界开放」用的哨兵（`hi: null`）
_INF = float("inf")

#: `aggs()` 的聚合种类 → runtime helper（与 `$sum` 等函数的扫描形态同一实现）
_AGG_FUNCS = {"sum": _sm, "count": _ct, "max": _mx, "min": _mn, "avg": _av}


def _norm_path(key):
    """``'id'`` / ``'$.id'`` / ``'$.a.b'`` → 列名元组。"""
    if key.startswith("$."):
        key = key[2:]
    elif key.startswith("$"):
        key = key[1:]
    return tuple(key.split(".")) if "." in key else (key,)


def _mk_getter(key, pos=None):
    """把右键（列名或 ``$.`` 路径）编译成一个取值的函数。

    复合键传列表/元组：逐个取分量，任一分量为 ``None`` 时整体返回 ``None``
    （NULL 分量永不匹配），否则返回元组——与生成代码里的探测键形状一致。

    ``pos`` 是 CSV 形状的「列名 → 列下标」映射（dict 行为 ``None``）：

    * ``None``：行是 dict，取键就是 ``row.get(name)``——**旧口径逐字未变**。
    * 非 ``None``：行是数组，按位置取 ``row[i]``。列名不在标题里时取到 ``None``
      （与 dict 行缺列时 ``row.get`` 得 ``None`` 同口径），不报错。
      多段路径（``$.a.b``）在数组行上无意义，建索引时就**显式报错**，
      不静默恒未命中。
    """
    if type(key) is list or type(key) is tuple:
        if not key:
            raise ValueError("复合键不能为空")
        getters = [_mk_getter(k, pos) for k in key]

        def get_composite(row):
            vals = []
            for g in getters:
                v = g(row)
                if v is None:
                    return None
                vals.append(v)
            return tuple(vals)

        return get_composite
    parts = _norm_path(key)
    if pos is not None:
        if len(parts) > 1:
            raise ValueError(
                "CSV 形状（列标题 + 数组行）的行没有嵌套结构，右键不能用路径 "
                "%r；请直接写列名，或改用 dict 行的表" % (key,))
        i = pos.get(parts[0])
        if i is None:
            return lambda row: None
        return lambda row: row[i]
    if len(parts) == 1:
        name = parts[0]
        return lambda row: row.get(name)

    def get(row):
        v = row
        for p in parts:
            if not isinstance(v, (dict, MappingProxyType)):
                return None
            v = v.get(p)
            if v is None:
                return None
        return v

    return get


def _key_id(key):
    """索引缓存键：复合键用元组，单键用字符串。"""
    if type(key) is list or type(key) is tuple:
        return tuple(key)
    return key


def _row_dict(row, columns):
    """把一行还原成 dict：dict 行原样浅拷贝，CSV 形状的数组行按标题配列。

    只在**出口**（``gr`` / ``gar`` / ``q`` / ``qa`` / ``pr`` / ``pra``）调用，
    索引与探测路径上不调用——那里始终只持有行引用。
    """
    if columns is None:
        return dict(row)
    return dict(zip(columns, row))


def _cell(row, col, pos):
    """按行形态取一列：dict 行 ``row.get``，CSV 数组行按「列名 → 下标」取。

    ``pos`` 为 ``None`` 即 dict 形态（旧口径）；否则是列名到下标的下标表。
    数组行里没有这一列时得 ``None``——与 dict 行缺列时 ``row.get`` 的结果同口径。
    """
    if pos is None:
        return row.get(col)
    i = pos.get(col)
    return None if i is None else row[i]


class Index:
    """哈希索引。一个 ``Table`` 可以挂多个，索引只存行引用。

    分桶：``strict`` 按值的 ``type`` 分到 ``b_int`` / ``b_str`` / ``b_float`` /
    ``b_bool`` / ``b_other``（左键类型可证时生成代码直接进桶，省一次 ``type()``）；
    ``loose`` 一律 ``str(v)`` 后落 ``b_loose``。
    """

    def __init__(self, table, key, mode="strict", strategy="one"):
        self.table = table
        self.key = key
        self.mode = mode
        self.strategy = strategy
        self.b_int = {}
        self.b_str = {}
        self.b_float = {}
        self.b_bool = {}
        self.b_other = {}
        self.b_loose = {}
        self.columns = table.columns
        self._pos = table._pos
        self._get = _mk_getter(key, self._pos)
        self._agg = {}
        self._aggs = {}
        self._build()

    # -- 构建 -------------------------------------------------------------
    def _build(self):
        rows = self.table.rows
        if rows is None:
            raise RuntimeError(
                "Table 的行数据已释放（keep_rows=False），无法再建索引")
        get = self._get
        all_mode = self.strategy == "all"
        loose = self.mode == "loose"
        bi, bs, bf, bb, bo = (self.b_int, self.b_str, self.b_float,
                              self.b_bool, self.b_other)
        for row in rows:
            k = get(row)
            if k is None:            # NULL 永不匹配
                continue
            if isinstance(k, _FrozenList):
                # A source list key remains unhashable under the immutable
                # snapshot representation, just as it was before freezing.
                continue
            if loose:
                k = str(k)
                d = self.b_loose
            else:
                t = type(k)
                if t is str:
                    d = bs
                elif t is bool:
                    d = bb
                elif t is int:
                    d = bi
                elif t is float:
                    d = bf
                else:
                    try:
                        hash(k)
                    except TypeError:
                        continue     # 不可哈希的值不进索引（标量键永远不会命中）
                    d = bo
            if all_mode:
                cur = d.get(k)
                if cur is None:
                    d[k] = [row]
                else:
                    cur.append(row)
            elif k in d:
                if self.strategy == "one":
                    raise ValueError(
                        "右表键重复：%r 的 %r 命中多行（strategy='one'）；"
                        "改用 strategy='first' 或 'all'" % (self.key, k))
                # strategy='first'：保留首条
            else:
                d[k] = row
        for name in ("b_int", "b_str", "b_float", "b_bool", "b_other",
                     "b_loose"):
            bucket = getattr(self, name)
            frozen = {key: (_FrozenList(value) if isinstance(value, list)
                            else value) for key, value in bucket.items()}
            setattr(self, name, MappingProxyType(frozen))

    # -- 探测 -------------------------------------------------------------
    def _probe(self, k):
        """把探测键规整成索引里存的样子。

        复合键的左键是数组（``[1,'x']``），索引里存的是元组；不转就永远探测不到
        （``list`` 不可哈希，还会在 ``dict.get`` 上抛 ``TypeError``）。``loose``
        两侧必须 ``str()`` 同一个形状——先折元组再 ``str()``：否则左键得
        ``"[1, 'x']"``、索引里存的是 ``"(1, 'x')"``，复合键永不命中。
        """
        if type(k) is list:
            k = tuple(k)
        if self.mode == "loose":
            return str(k)
        return k

    def bucket(self, k):
        """按左键类型选桶（strict）；loose 恒为 ``b_loose``。"""
        if self.mode == "loose":
            return self.b_loose
        t = type(k)
        if t is str:
            return self.b_str
        if t is int:
            return self.b_int
        if t is float:
            return self.b_float
        if t is bool:
            return self.b_bool
        return self.b_other

    def g(self, k):
        """``one`` / ``first``：返回行或 ``None``。

        返回的是 Table 内部冻结快照的行对象；其内置容器不可改写。
        """
        k = self._probe(k)
        return self.bucket(k).get(k)

    def a(self, k):
        """``all``：返回行列表；未命中返回 ``()``（只读，不共享可写容器）。

        命中时返回不可变序列，行元素也来自 Table 的冻结快照。
        """
        k = self._probe(k)
        rows = self.bucket(k).get(k, _EMPTY)
        return _FrozenList(rows) if rows is not _EMPTY else _EMPTY

    # -- 生成代码入口（`$lookup` 编译到这些方法，见 codegen.lookup）---------
    def gv(self, k, col):
        """``one`` / ``first`` + 列：命中行的列值，未命中 ``None``。

        右表行里没有这一列时同样得 ``None``（与「该列值为 null」不可区分）。
        """
        cols = self.columns
        k = self._probe(k)
        r = self.bucket(k).get(k)
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return None if r is None else r.get(col)
        return None if r is None else _cell(r, col, self._pos)

    def ga(self, k, col):
        """``all`` + 列：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        cols = self.columns
        k = self._probe(k)
        rows = self.bucket(k).get(k, _EMPTY)
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return [v for v in (r.get(col) for r in rows) if v is not None]
        pos = self._pos
        return [v for v in (_cell(r, col, pos) for r in rows) if v is not None]

    def gr(self, k):
        """``one`` / ``first`` + 整行：行副本，未命中 ``undefined``。"""
        cols = self.columns
        k = self._probe(k)
        r = self.bucket(k).get(k)
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return _U if r is None else dict(r)
        return _U if r is None else _row_dict(r, cols)

    def gar(self, k):
        """``all`` + 整行：行副本列表，未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return [dict(r) for r in self.a(k)]
        return [_row_dict(r, cols) for r in self.a(k)]

    def _cand(self, k):
        """谓词形态的候选行：``all`` 桶是列表，``one``/``first`` 桶是单行。

        未命中时桶取不到值，必须返回空元组——否则 ``(_EMPTY,)`` 会被当成一行
        候选，谓词里访问字段即 ``AttributeError``。
        """
        k = self._probe(k)
        v = self.bucket(k).get(k, _EMPTY)
        if self.strategy == "all":
            return v
        if v is _EMPTY or v is None:
            return ()
        return (v,)

    def q(self, k, left, pred, col):
        """谓词：首个命中的行（取列或整行副本；未命中列值 ``None``、整行 ``undefined``）。

        谓词拿到的是冻结行（dict 形态）或按列名构造的行 dict；生成码里的谓词按
        ``_r['列名']`` 取值，所以 CSV 形状的行先按标题配成 dict 再交给谓词。
        """
        cols = self.columns
        if cols is None:          # dict 行：谓词拿行本身、出口 dict(r)/r.get——HEAD 口径
            for r in self._cand(k):
                if pred(left, r):
                    return dict(r) if col is None else r.get(col)
            return _U if col is None else None
        pos = self._pos
        for r in self._cand(k):
            d = _row_dict(r, cols)
            if pred(left, d):
                return d if col is None else _cell(r, col, pos)
        return _U if col is None else None

    def qa(self, k, left, pred, col):
        """谓词 + 全量：所有命中的列值（跳过 ``None``）或行副本。

        同 ``q``：dict 行把冻结行交给谓词，CSV 形状的行先按标题配成 dict 再交。
        """
        out = []
        cols = self.columns
        if cols is None:          # dict 行：谓词拿行本身——HEAD 口径，逐字未变
            for r in self._cand(k):
                if pred(left, r):
                    if col is None:
                        out.append(dict(r))
                    else:
                        v = r.get(col)
                        if v is not None:
                            out.append(v)
            return out
        pos = self._pos
        for r in self._cand(k):
            d = _row_dict(r, cols)
            if pred(left, d):
                if col is None:
                    out.append(d)
                else:
                    v = _cell(r, col, pos)
                    if v is not None:
                        out.append(v)
        return out

    # -- 聚合（C7）：按列缓存，`$sum($lookup(...,'all'))` 变 O(1) ------------
    def agg(self, col, kind):
        """``kind`` ∈ ``sum/count/max/min/avg``；只对 ``all`` 索引有意义。"""
        if kind not in ("sum", "count", "max", "min", "avg"):
            raise ValueError(
                "聚合种类必须是 'sum' / 'count' / 'max' / 'min' / 'avg'，"
                "得到 %r" % (kind,))
        cache = self._agg.get((col, kind))
        if cache is not None:
            return cache
        if self.strategy != "all":
            raise ValueError("聚合预计算只对 strategy='all' 的索引有意义")
        # dict 行（``_pos is None``）时 ``_mk_getter`` 返回的就是 HEAD 的
        # ``lambda row: row.get(name)``，逐行仍只有一次调用——不额外加壳。
        get = _mk_getter(col, self._pos)
        out = {}
        for k, rows in self._iter_buckets():
            vals = []
            for row in rows:
                v = get(row)
                if v is None:
                    continue
                vals.append(v)
            if not vals:
                out[k] = 0 if kind in ("sum", "count") else None
            elif kind == "sum":
                out[k] = sum(vals)
            elif kind == "count":
                out[k] = len(vals)
            elif kind == "max":
                out[k] = max(vals)
            elif kind == "min":
                out[k] = min(vals)
            else:
                out[k] = sum(vals) / len(vals)
        self._agg[(col, kind)] = out
        return out

    def aggs(self, k, col, kind):
        """``$sum/$count/$max/$min/$average($lookup(...,'all'))``：按左键取聚合值。

        逐值与扫描形态**完全等价**：对 ``ga(k, col)`` 得到的同一个列表套同一个
        运行时函数（``_sm`` / ``_ct`` / ``_mn`` / ``_mx`` / ``_av``），所以空桶、
        布尔、``undefined``、非数值元素的边界口径与 ``$sum($lookup(...))`` 一致
        （空桶 ``sum``/``count`` 得 ``0``，``max``/``min``/``average`` 得 ``undefined``）。
        区别只在于命中一次后按「列 + 种类 + 键」记住结果，左键重复时不再扫桶。

        未命中返回与空桶相同的值（不是 ``undefined``）：``ga`` 未命中给 ``[]``。
        """
        fn = _AGG_FUNCS.get(kind)
        if fn is None:
            raise ValueError(
                "聚合种类必须是 'sum' / 'count' / 'max' / 'min' / 'avg'，"
                "得到 %r" % (kind,))
        if self.strategy != "all":
            raise ValueError("聚合预计算只对 strategy='all' 的索引有意义")
        ck = (col, kind)
        cache = self._aggs.get(ck)
        if cache is None:
            cache = {}
            self._aggs[ck] = cache
        key = self._probe(k)
        try:
            return cache[key]
        except KeyError:
            pass
        rows = self.bucket(key).get(key, _EMPTY)
        cols = self.columns
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            v = fn([x for x in (r.get(col) for r in rows) if x is not None])
        else:
            pos = self._pos
            v = fn([x for x in (_cell(r, col, pos) for r in rows)
                    if x is not None])
        cache[key] = v
        return v

    def _iter_buckets(self):
        for d in (self.b_int, self.b_str, self.b_float, self.b_bool,
                  self.b_other, self.b_loose):
            for k, v in d.items():
                yield k, v

    def spec(self):
        return ("hash", self.key, self.mode, self.strategy, None)


class _IndexDict(Index):
    """dict 行专用索引：``Table.index`` 在 ``columns is None`` 时直接选这个类。

    行形态在**构造期**就已经确定（``Table`` 只会有一种行形态），所以没必要在
    每次取值的调用里再判一次——判定提到这里，方法体就是 HEAD 原文，逐字未变：
    每次 ``gv`` / ``gr`` 只付 HEAD 的那几次操作，没有 ``self.columns`` 读取、
    没有 ``is None`` 比较、没有 ``_cell`` / ``_row_dict`` 这层壳。

    ``Index`` 本体保留判定分支，所以手工 ``Index(table)`` 传任何行形态都仍然
    正确，只是走不到这条快路。
    """

    def gv(self, k, col):
        """``one`` / ``first`` + 列：命中行的列值，未命中 ``None``。

        右表行里没有这一列时同样得 ``None``（与「该列值为 null」不可区分）。
        """
        k = self._probe(k)
        r = self.bucket(k).get(k)
        return None if r is None else r.get(col)

    def ga(self, k, col):
        """``all`` + 列：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        k = self._probe(k)
        rows = self.bucket(k).get(k, _EMPTY)
        return [v for v in (r.get(col) for r in rows) if v is not None]

    def gr(self, k):
        """``one`` / ``first`` + 整行：行副本，未命中 ``undefined``。"""
        k = self._probe(k)
        r = self.bucket(k).get(k)
        return _U if r is None else dict(r)

    def gar(self, k):
        """``all`` + 整行：行副本列表，未命中 ``[]``。"""
        return [dict(r) for r in self.a(k)]

    def q(self, k, left, pred, col):
        """谓词：首个命中的行（取列或整行副本；未命中列值 ``None``、整行 ``undefined``）。"""
        for r in self._cand(k):
            if pred(left, r):
                return dict(r) if col is None else r.get(col)
        return _U if col is None else None

    def qa(self, k, left, pred, col):
        """谓词 + 全量：所有命中的列值（跳过 ``None``）或行副本。"""
        out = []
        for r in self._cand(k):
            if pred(left, r):
                if col is None:
                    out.append(dict(r))
                else:
                    v = r.get(col)
                    if v is not None:
                        out.append(v)
        return out

    # -- 聚合（C7）：按列缓存，`$sum($lookup(...,'all'))` 变 O(1) ------------
    def agg(self, col, kind):
        """``kind`` ∈ ``sum/count/max/min/avg``；只对 ``all`` 索引有意义。"""
        if kind not in ("sum", "count", "max", "min", "avg"):
            raise ValueError(
                "聚合种类必须是 'sum' / 'count' / 'max' / 'min' / 'avg'，"
                "得到 %r" % (kind,))
        cache = self._agg.get((col, kind))
        if cache is not None:
            return cache
        if self.strategy != "all":
            raise ValueError("聚合预计算只对 strategy='all' 的索引有意义")
        get = _mk_getter(col)
        out = {}
        for k, rows in self._iter_buckets():
            vals = []
            for row in rows:
                v = get(row)
                if v is None:
                    continue
                vals.append(v)
            if not vals:
                out[k] = 0 if kind in ("sum", "count") else None
            elif kind == "sum":
                out[k] = sum(vals)
            elif kind == "count":
                out[k] = len(vals)
            elif kind == "max":
                out[k] = max(vals)
            elif kind == "min":
                out[k] = min(vals)
            else:
                out[k] = sum(vals) / len(vals)
        self._agg[(col, kind)] = out
        return out

    def aggs(self, k, col, kind):
        """``$sum/$count/$max/$min/$average($lookup(...,'all'))``：按左键取聚合值。

        逐值与扫描形态**完全等价**：对 ``ga(k, col)`` 得到的同一个列表套同一个
        运行时函数（``_sm`` / ``_ct`` / ``_mn`` / ``_mx`` / ``_av``），所以空桶、
        布尔、``undefined``、非数值元素的边界口径与 ``$sum($lookup(...))`` 一致
        （空桶 ``sum``/``count`` 得 ``0``，``max``/``min``/``average`` 得 ``undefined``）。
        区别只在于命中一次后按「列 + 种类 + 键」记住结果，左键重复时不再扫桶。

        未命中返回与空桶相同的值（不是 ``undefined``）：``ga`` 未命中给 ``[]``。
        """
        fn = _AGG_FUNCS.get(kind)
        if fn is None:
            raise ValueError(
                "聚合种类必须是 'sum' / 'count' / 'max' / 'min' / 'avg'，"
                "得到 %r" % (kind,))
        if self.strategy != "all":
            raise ValueError("聚合预计算只对 strategy='all' 的索引有意义")
        ck = (col, kind)
        cache = self._aggs.get(ck)
        if cache is None:
            cache = {}
            self._aggs[ck] = cache
        key = self._probe(k)
        try:
            return cache[key]
        except KeyError:
            pass
        rows = self.bucket(key).get(key, _EMPTY)
        v = fn([x for x in (r.get(col) for r in rows) if x is not None])
        cache[key] = v
        return v


class RangeIndex:
    """区间索引：按 ``lo`` 排序 + bisect；``pick(x)`` 找 ``lo <= x < hi`` 的行。

    ``hi`` 为 ``None`` 表示上界开放（``lo <= x``），按 ``+inf`` 处理——否则
    「最后一档没有上界」这种最常见的税率/阶梯表永远命中不了。
    """

    def __init__(self, table, key, hi, mode="strict", strategy="one"):
        self.table = table
        self.key = key
        self.hi = hi
        self.mode = mode
        self.strategy = strategy
        self.columns = table.columns
        self._pos = table._pos
        get_lo = _mk_getter(key, self._pos)
        get_hi = _mk_getter(hi, self._pos)
        rows = table.rows
        if rows is None:
            # 与 `Index._build` 同口径：行数据已释放时**显式报错**，不能静默建成
            # 空索引——那会让后续查询永远未命中，错得无声无息。
            raise RuntimeError(
                "Table 的行数据已释放（keep_rows=False），无法再建索引")
        pairs = []
        for row in rows:
            lo = get_lo(row)
            if lo is None:
                continue
            h = get_hi(row)
            pairs.append((lo, _INF if h is None else h, row))
        pairs.sort(key=lambda p: p[0])
        self._los = tuple(p[0] for p in pairs)
        self._his = tuple(p[1] for p in pairs)
        self._rows = tuple(p[2] for p in pairs)

    def pick(self, x):
        """第一个命中的行；区间可重叠时从后往前扫。"""
        i = bisect_right(self._los, x) - 1
        los = self._los
        his = self._his
        while i >= 0:
            if his[i] > x:
                return self._rows[i]
            # 后面的区间 lo 更大，不会更早命中；往前继续找重叠区间
            i -= 1
        return None

    def pick_all(self, x):
        """命中的**全部**行（区间可重叠时会有多条），按 ``lo`` 升序。"""
        i = bisect_right(self._los, x) - 1
        los = self._los
        his = self._his
        rows = self._rows
        out = []
        while i >= 0:
            if his[i] > x:
                out.append(rows[i])
            i -= 1
        out.reverse()
        return out

    def pv(self, x, col):
        """区间 + 列：命中行的列值，未命中 ``None``。"""
        cols = self.columns
        r = self.pick(x)
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return None if r is None else r.get(col)
        return None if r is None else _cell(r, col, self._pos)

    def pr(self, x):
        """区间 + 整行：行副本，未命中 ``undefined``。"""
        cols = self.columns
        r = self.pick(x)
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return _U if r is None else dict(r)
        return _U if r is None else _row_dict(r, cols)

    def pva(self, x, col):
        """区间 + 列 + ``all``：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return [v for v in (r.get(col) for r in self.pick_all(x))
                    if v is not None]
        pos = self._pos
        return [v for v in (_cell(r, col, pos) for r in self.pick_all(x))
                if v is not None]

    def pra(self, x):
        """区间 + 整行 + ``all``：命中行的副本列表，未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：HEAD 口径，逐字未变
            return [dict(r) for r in self.pick_all(x)]
        return [_row_dict(r, cols) for r in self.pick_all(x)]

    def spec(self):
        return ("range", self.key, self.mode, self.strategy, self.hi)


class _RangeIndexDict(RangeIndex):
    """dict 行专用区间索引：``Table.range`` 在 ``columns is None`` 时直接选它。

    同 ``_IndexDict``：行形态在构造期已定，取值方法体就是 HEAD 原文，逐字未变，
    每次命中的调用里没有 ``self.columns`` / ``is None`` / ``_row_dict`` 的开销。
    ``RangeIndex`` 本体保留判定分支，手工构造仍对两种行形态都正确。
    """

    def pv(self, x, col):
        """区间 + 列：命中行的列值，未命中 ``None``。"""
        r = self.pick(x)
        return None if r is None else r.get(col)

    def pr(self, x):
        """区间 + 整行：行副本，未命中 ``undefined``。"""
        r = self.pick(x)
        return _U if r is None else dict(r)

    def pva(self, x, col):
        """区间 + 列 + ``all``：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        return [v for v in (r.get(col) for r in self.pick_all(x)) if v is not None]

    def pra(self, x):
        """区间 + 整行 + ``all``：命中行的副本列表，未命中 ``[]``。"""
        return [dict(r) for r in self.pick_all(x)]


def _csv_columns(seq):
    """校验 CSV 形状并拆出 ``(列标题元组, 数据行列表)``；不合法就报错。

    形状要求（**全部**满足才按 CSV 解读，缺一条就报错，绝不静默降级）：

    1. 外层恰好两个元素：``[列标题, 数据行]``；
    2. 列标题是 ``list``/``tuple``，每个元素都是 ``str``，且互不重复；
    3. 数据行是 ``list``/``tuple``，每个元素也是 ``list``/``tuple``（可以是空表）；
    4. 每个数据行的长度**等于**列数——不补 ``None``，也不截断。
    """
    n = len(seq)
    if n != 2:
        raise ValueError(
            "Table 的行形态无法判别：首个元素是数组，说明想传 CSV 形状，但外层的 "
            "%d 个元素不是 [列标题, 数据行] 的两元素形状。CSV 形状必须恰好两个"
            "元素：[[\"a\",\"b\"], [[1,2],[3,4]]]；dict 行请写 "
            "[{\"a\":1,\"b\":2}, ...]" % (n,))
    cols, data = seq[0], seq[1]
    for i, c in enumerate(cols):
        if not isinstance(c, str):
            raise ValueError(
                "Table 的行形态无法判别：CSV 形状的第一个元素必须是列标题（全是"
                "字符串），但第 %d 个是 %r（%s）。若你想传的其实是「没有列名的"
                "数据行」，请改用 dict 行，或把数据行包在第二层并给出列名："
                "[[\"a\",\"b\"], [[1,2],[3,4]]]" % (i, c, type(c).__name__))
    seen = set()
    for i, c in enumerate(cols):
        if c in seen:
            raise ValueError(
                "Table 的 CSV 形状列标题重复：%r 出现在第 %d 个位置。列名是取列的"
                "唯一依据，重复就无法确定取哪一列" % (c, i))
        seen.add(c)
    if isinstance(data, dict):
        raise ValueError(
            "Table 的 CSV 形状第二个元素必须是数据行数组，得到 dict %r。"
            "dict 行形态不需要列标题，请直接传 [{\"a\":1}, ...]" % (data,))
    if not isinstance(data, (list, tuple)):
        raise ValueError(
            "Table 的 CSV 形状第二个元素必须是数据行数组（每行一个数组），得到 "
            "%r（%s）；写成 [[\"a\",\"b\"], [[1,2],[3,4]]]"
            % (data, type(data).__name__))
    width = len(cols)
    for i, row in enumerate(data):
        if not isinstance(row, (list, tuple)):
            raise ValueError(
                "Table 的 CSV 形状第 %d 个数据行不是数组，而是 %r（%s）。数据行必须"
                "包在第二层：[[\"a\",\"b\"], [[1,2],[3,4]]]" %
                (i, row, type(row).__name__))
        if len(row) != width:
            raise ValueError(
                "Table 的 CSV 形状第 %d 个数据行有 %d 列，与列标题的 %d 列不符："
                "%r vs %r。不静默补 null——那会让 join 结果错得无声无息；"
                "请自行补齐/裁齐数据行" % (i, len(row), width, row, list(cols)))
    return tuple(cols), list(data)


def _table_shape(seq):
    """判别 ``Table`` 的行形态，返回 ``(columns, rows, pos)``。

    确定性判别，顺序如下（**不猜**）：

    1. 空序列 → dict 形态（0 行；没有可判别的元素）。
    2. 首元素是 ``dict`` → dict 形态；其余元素必须都是 ``dict``，否则报错。
    3. 首元素是 ``list``/``tuple`` → **只**按 CSV 形状解读（见 ``_csv_columns``），
       任一条不满足就报错。歧义形态 ``[[1,2],[3,4]]``（无列名的两行两列？还是
       标题 ``[1,2]`` + 数据 ``[3,4]``？）落在这里，一律报错并给出正确写法。
    4. 其余类型 → 报错。

    ``columns is None`` 表示 dict 行（旧口径，取列用 ``row.get``）；否则是列标题
    元组，``pos`` 是「列名 → 下标」。Table 构造时会复制并冻结内置容器；自定义
    对象保留引用。
    """
    first = seq[0] if seq else None
    if not seq:
        return None, [], None
    if isinstance(first, dict):
        for i, r in enumerate(seq):
            if not isinstance(r, dict):
                raise TypeError(
                    "Table 的行形态不一致：首行是 dict，第 %d 个元素是 %r（%s）。"
                    "dict 行表里每一行都必须是 dict" % (i, r, type(r).__name__))
        return None, list(seq), None
    if isinstance(first, (list, tuple)):
        cols, rows = _csv_columns(seq)
        return cols, rows, {c: i for i, c in enumerate(cols)}
    raise TypeError(
        "Table 的行形态无法判别：首行是 %r（%s）。只接受 dict 行 "
        "[{\"id\":1}, ...] 或 CSV 形状 [[\"id\",\"name\"], [[1,\"Ada\"]]]"
        % (first, type(first).__name__))


def _freeze_rows(rows):
    """Build an isolated immutable outer snapshot of table rows."""
    return _FrozenList(_freeze_value(row) for row in rows)


class Table:
    """一份行数据 + 若干索引。``index()`` 按 ``(key, mode, strategy)`` 幂等去重。

    行形态由 ``rows`` 的**形状**决定（见模块 docstring 与 ``_table_shape``）：
    dict 行列表，或 ``[列标题, 数据行]`` 的 CSV 形状。``columns`` 为 ``None``
    表示 dict 行；否则是列标题元组，``self._pos`` 是列名到下标的下标表。
    """

    def __init__(self, rows, keep_rows=True):
        if isinstance(rows, Table):
            self.columns = rows.columns
            self._pos = rows._pos
            self._rows = None if rows.rows is None else rows.rows
        else:
            if not isinstance(rows, (list, tuple)):
                rows = list(rows)
            self.columns, shaped_rows, self._pos = _table_shape(rows)
            self._rows = _freeze_rows(shaped_rows)
        self.keep_rows = bool(keep_rows)
        self._indexes = {}
        # The state lock protects cache publication and the rows lifecycle only.
        # Expensive per-index scans run under a cache-key lock, never this lock.
        self._lock = RLock()
        self._state_changed = Condition(self._lock)
        self._build_locks = {}
        self._active_builds = 0
        self._release_requested = False
        self._released = False

    @property
    def rows(self):
        """Read-only row snapshot; ``release`` may replace it with ``None``."""
        return self._rows

    # -- 建索引 -----------------------------------------------------------
    def _index_for(self, ck, build):
        """Return a cached index, coordinating only this cache key's build.

        A reservation is counted while holding ``_lock`` before waiting for the
        per-key lock. Once release starts, existing reservations may finish;
        new cache misses fail. This keeps ``rows`` alive for every in-flight
        constructor while allowing unrelated keys to scan concurrently.
        """
        with self._lock:
            cached = self._indexes.get(ck)
            if cached is not None:
                return cached
            if self._release_requested or self._rows is None:
                raise RuntimeError("Table 行数据已释放，不能再构建索引")
            entry = self._build_locks.get(ck)
            if entry is None:
                entry = self._build_locks[ck] = {"lock": RLock(), "users": 0}
            # Count both the builder and waiters before they can block on the
            # per-key lock. This prevents an exiting caller from evicting an
            # entry that another caller has already reserved.
            entry["users"] += 1
            self._active_builds += 1

        try:
            with entry["lock"]:
                with self._lock:
                    cached = self._indexes.get(ck)
                    if cached is not None:
                        return cached
                    # release waits for this reservation, so rows remain present.
                index = build()
                with self._lock:
                    self._indexes[ck] = index
                    return index
        finally:
            with self._state_changed:
                entry["users"] -= 1
                if entry["users"] == 0 and self._build_locks.get(ck) is entry:
                    del self._build_locks[ck]
                self._active_builds -= 1
                if self._active_builds == 0:
                    self._state_changed.notify_all()

    def index(self, key, mode="strict", strategy="one"):
        if mode not in ("strict", "loose"):
            raise ValueError("mode 必须是 'strict' 或 'loose'，得到 %r" % (mode,))
        if strategy not in ("one", "first", "all"):
            raise ValueError(
                "strategy 必须是 'one' / 'first' / 'all'，得到 %r" % (strategy,))
        ck = ("hash", _key_id(key), mode, strategy, None)
        cls = Index if self.columns is not None else _IndexDict
        return self._index_for(ck, lambda: cls(self, key, mode, strategy))

    def range(self, key, hi, mode="strict", strategy="one"):
        """区间索引（按 ``(key, hi, mode, strategy)`` 幂等）。

        ``mode`` / ``strategy`` 只用于规格匹配：``RangeIndex`` 本身恒按
        「严格 + 单条」语义工作，但 ``specs_of`` 里用户写的模式/策略会带过来，
        规格必须原样记住，否则 ``bind`` 永远匹配不上。
        """
        if hi is None:
            raise ValueError(
                "range() 的 hi 必须是上界列名（列名、路径或列名序列），得到 None；"
                "上界无界的行请在数据里写 null，别把 hi 传成 None")
        ck = ("range", _key_id(key), mode, strategy, hi)
        cls = RangeIndex if self.columns is not None else _RangeIndexDict
        return self._index_for(ck, lambda: cls(self, key, hi, mode, strategy))

    def find(self, kind, key, mode, strategy, hi):
        """按规格找已有索引（``bind`` 用）；没有返回 ``None``。"""
        with self._lock:
            ck = (kind, _key_id(key), mode, strategy, hi)
            idx = self._indexes.get(ck)
            if idx is not None or kind != "range":
                return idx
            # The cache is only mutated under this lock; take a short snapshot so
            # fallback matching does not hold the lifecycle lock while scanning.
            indexes = tuple(self._indexes.items())
        kid = _key_id(key)
        for (kind2, k2, _m, _s, h2), value in indexes:
            if kind2 == "range" and k2 == kid and h2 == hi:
                return value
        return None

    def release(self):
        """释放行数据；等待已登记的索引构建完成后禁止新的 miss。"""
        with self._state_changed:
            if self.keep_rows:
                raise RuntimeError("keep_rows=True 的 Table 不允许释放行数据")
            if self._released:
                return
            self._release_requested = True
            while self._active_builds:
                self._state_changed.wait()
            self._rows = None
            self._released = True
            self._state_changed.notify_all()

    def __len__(self):
        with self._lock:
            return 0 if self._rows is None else len(self._rows)

    def __repr__(self):
        with self._lock:
            return "<dcg.Table rows=%r indexes=%d>" % (
                0 if self._rows is None else len(self._rows), len(self._indexes))


class _BoundTable(Table):
    """A per-prepare/bind view of a table with schema-local index slots."""

    def __init__(self, table):
        self._table = table
        self._slots = {}

    def __getattribute__(self, name):
        if name in ("_table", "_slots", "__class__") or name.startswith("__"):
            return object.__getattribute__(self, name)
        if name.startswith("s") and name[1:].isdigit():
            slots = object.__getattribute__(self, "_slots")
            try:
                return slots[name]
            except KeyError:
                raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_table"), name)

    def __setattr__(self, name, value):
        if name in ("_table", "_slots"):
            object.__setattr__(self, name, value)
        elif name.startswith("s") and name[1:].isdigit():
            self._slots[name] = value
        else:
            setattr(self._table, name, value)


def _as_table(v):
    if isinstance(v, Table):
        return v
    return Table(v)


def _spec_parts(spec):
    """规格：``(kind, key, mode, strategy, hi)`` 元组或同名字段的 dict。"""
    if isinstance(spec, dict):
        return (spec.get("kind", "hash"), spec["key"], spec.get("mode", "strict"),
                spec.get("strategy", "one"), spec.get("hi"))
    return spec


def prepare(specs, tables, release=True):
    """按规格建齐索引并绑定槽位 ``s0``、``s1``…

    ``specs`` 是有序的规格列表（顺序即槽位号），每项
    ``(kind, key, mode, strategy, hi)``。``tables`` 的值可以是 ``Table`` 或裸行列表
    （裸列表会被包成 ``Table``，此时忽略其 ``keep_rows``）。返回值中的绑定视图
    始终按本次调用隔离，槽位不会写回原始 ``Table``。
    """
    bound = {}
    for i, spec in enumerate(specs):
        kind, key, mode, strategy, hi = _spec_parts(spec)
        name = spec["table"] if isinstance(spec, dict) else None
        if name is None:
            raise TypeError("规格缺少表名")
        if name not in tables:
            # 与 `_tm` 同口径：缺表要说清注入了什么，别甩裸 `KeyError`
            raise TypeError("表 %r 未注入；已注入：%s" % (
                name, sorted(tables) if hasattr(tables, "__iter__") else tables))
        table = _as_table(tables[name])
        if kind == "range":
            idx = table.range(key, hi, mode, strategy)
        else:
            idx = table.index(key, mode, strategy)
        view = bound.get(name)
        if view is None:
            view = bound[name] = _BoundTable(table)
        setattr(view, "s%d" % i, idx)
    if release:
        for t in bound.values():
            if not t.keep_rows and t.rows is not None:
                t.release()
    return bound


def _tm(tables, specs):
    """``run(_d, _t)`` 的入口：规整成 ``Table``、按规格绑定槽位，返回 ``{名: Table}``。

    裸行列表会被包成 ``Table``（每次调用都重建索引——性能敏感场景请直接传
    ``Table`` 或先 ``prepare``）。``keep_rows=False`` 的 Table 在这里**不**释放行。
    """
    if not tables:
        need = sorted({s["table"] for s in specs})
        raise TypeError(
            "未注入表：schema 需要 %s；请写 run(data, tables={...})" % need)
    bound = {}
    for name, v in tables.items():
        bound[name] = v if isinstance(v, Table) else Table(v)
    for spec in specs:
        if spec["table"] not in bound:
            raise TypeError("表 %r 未注入；已注入：%s" % (
                spec["table"], sorted(bound)))
    return prepare(specs, bound, release=False)


def bind(specs, tables):
    """只做规格匹配与槽位绑定：索引必须已存在，缺就报错并列出。"""
    bound = {}
    for i, spec in enumerate(specs):
        kind, key, mode, strategy, hi = _spec_parts(spec)
        name = spec["table"] if isinstance(spec, dict) else None
        if name is None:
            raise TypeError("规格缺少表名")
        table = tables.get(name) if hasattr(tables, "get") else None
        if not isinstance(table, Table):
            raise TypeError(
                "bind 的 tables[%r] 必须是 dcg.Table，得到 %r；裸列表请用 dcg.prepare"
                % (name, type(table).__name__))
        idx = table.find(kind, key, mode, strategy, hi)
        if idx is None:
            with table._lock:
                index_specs = tuple(v.spec() for v in table._indexes.values())
            have = sorted("%s/%s/%s" % (s[1], s[2], s[3])
                          for s in index_specs)
            raise ValueError(
                "表 %r 缺少索引 %s；现有：%s" % (
                    name, "%s/%s/%s" % (key, mode, strategy),
                    ", ".join(have) or "无"))
        view = bound.get(name)
        if view is None:
            view = bound[name] = _BoundTable(table)
        setattr(view, "s%d" % i, idx)
    return bound
