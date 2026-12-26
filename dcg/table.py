# -*- coding: utf-8 -*-
"""Runtime tables and indexes for hash and interval joins."""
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

#: `all` 策略未命中的返回值（空元组，只读；生成代码里绑成局部名）。
_EMPTY = ()
#: 区间索引里「上界开放」用的哨兵（`hi: null`）。
_INF = float("inf")

#: `aggs()` 的聚合种类 → runtime helper（与 `$sum` 等函数的扫描形态同一实现）。
_AGG_FUNCS = {"sum": _sm, "count": _ct, "max": _mx, "min": _mn, "avg": _av}


def _norm_path(key):
    """Normalize a field name or ``$`` path into path components."""
    if key.startswith("$."):
        key = key[2:]
    elif key.startswith("$"):
        key = key[1:]
    return tuple(key.split(".")) if "." in key else (key,)


def _mk_getter(key, pos=None):
    """Compile a column/path getter, using positions for array rows."""
    if type(key) is list or type(key) is tuple:
        if not key:
            raise ValueError("复合键不能为空")
        getters = [_mk_getter(k, pos) for k in key]

        def get_composite(row):
            """组合各键取值，遇到空分量时返回 None。"""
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
        """沿嵌套路径读取映射行，缺失或非映射时返回 None。"""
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
    """Return a hashable cache identity for a scalar or composite key."""
    if type(key) is list or type(key) is tuple:
        return tuple(key)
    return key


def _row_dict(row, columns):
    """Materialize an output row as a dictionary copy."""
    if columns is None:
        return dict(row)
    return dict(zip(columns, row))


def _cell(row, col, pos):
    """Read a column by key or position, returning ``None`` when absent."""
    if pos is None:
        return row.get(col)
    i = pos.get(col)
    return None if i is None else row[i]


class Index:
    """Hash index storing row references in type-specific or stringified buckets."""

    def __init__(self, table, key, mode="strict", strategy="one"):
        """缓存索引配置并基于表快照构建哈希桶。"""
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

    def _build(self):
        """扫描表行并按键类型填充不可变索引桶。"""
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
                # Preserve the existing treatment of unhashable list keys.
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
                # strategy='first'：保留首条。
            else:
                d[k] = row
        for name in ("b_int", "b_str", "b_float", "b_bool", "b_other",
                     "b_loose"):
            bucket = getattr(self, name)
            frozen = {key: (_FrozenList(value) if isinstance(value, list)
                            else value) for key, value in bucket.items()}
            setattr(self, name, MappingProxyType(frozen))

    def _probe(self, k):
        """把探测键规整成索引里存的样子。"""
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
        """``one`` / ``first``：返回行或 ``None``。"""
        k = self._probe(k)
        return self.bucket(k).get(k)

    def a(self, k):
        """``all``：返回行列表；未命中返回 ``()``（只读，不共享可写容器）。"""
        k = self._probe(k)
        rows = self.bucket(k).get(k, _EMPTY)
        return _FrozenList(rows) if rows is not _EMPTY else _EMPTY

    def gv(self, k, col):
        """``one`` / ``first`` + 列：命中行的列值，未命中 ``None``。"""
        cols = self.columns
        k = self._probe(k)
        r = self.bucket(k).get(k)
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return None if r is None else r.get(col)
        return None if r is None else _cell(r, col, self._pos)

    def ga(self, k, col):
        """``all`` + 列：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        cols = self.columns
        k = self._probe(k)
        rows = self.bucket(k).get(k, _EMPTY)
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return [v for v in (r.get(col) for r in rows) if v is not None]
        pos = self._pos
        return [v for v in (_cell(r, col, pos) for r in rows) if v is not None]

    def gr(self, k):
        """``one`` / ``first`` + 整行：行副本，未命中 ``undefined``。"""
        cols = self.columns
        k = self._probe(k)
        r = self.bucket(k).get(k)
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return _U if r is None else dict(r)
        return _U if r is None else _row_dict(r, cols)

    def gar(self, k):
        """``all`` + 整行：行副本列表，未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return [dict(r) for r in self.a(k)]
        return [_row_dict(r, cols) for r in self.a(k)]

    def _cand(self, k):
        """谓词形态的候选行：``all`` 桶是列表，``one``/``first`` 桶是单行。"""
        k = self._probe(k)
        v = self.bucket(k).get(k, _EMPTY)
        if self.strategy == "all":
            return v
        if v is _EMPTY or v is None:
            return ()
        return (v,)

    def q(self, k, left, pred, col):
        """谓词：首个命中的行（取列或整行副本；未命中列值 ``None``、整行 ``undefined``）。"""
        cols = self.columns
        if cols is None:          # dict 行：谓词直接接收行，出口再复制或取列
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
        """谓词 + 全量：所有命中的列值（跳过 ``None``）或行副本。"""
        out = []
        cols = self.columns
        if cols is None:          # dict 行：谓词拿行本身——保留 dict 行的直接取值路径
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
        # Keep dict-row access direct; array rows use the precomputed position map.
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
        """``$sum/$count/$max/$min/$average($lookup(...,'all'))``：按左键取聚合值。"""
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
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            v = fn([x for x in (r.get(col) for r in rows) if x is not None])
        else:
            pos = self._pos
            v = fn([x for x in (_cell(r, col, pos) for r in rows)
                    if x is not None])
        cache[key] = v
        return v

    def _iter_buckets(self):
        """按存储类别依次产出所有键及其行桶。"""
        for d in (self.b_int, self.b_str, self.b_float, self.b_bool,
                  self.b_other, self.b_loose):
            for k, v in d.items():
                yield k, v

    def spec(self):
        """返回描述当前哈希索引配置的规格元组。"""
        return ("hash", self.key, self.mode, self.strategy, None)


class _IndexDict(Index):
    """Fast hash-index path for dict rows, whose shape is known at construction."""

    def gv(self, k, col):
        """``one`` / ``first`` + 列：命中行的列值，未命中 ``None``。"""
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
        """``$sum/$count/$max/$min/$average($lookup(...,'all'))``：按左键取聚合值。"""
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
    """Sorted interval index for ``lo <= x < hi`` lookups."""

    def __init__(self, table, key, hi, mode="strict", strategy="one"):
        """缓存区间索引配置并排序保存有效区间及对应行。"""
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
            # A released table must not silently become an always-missing index.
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
            # Earlier intervals may overlap, so continue scanning backward.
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
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return None if r is None else r.get(col)
        return None if r is None else _cell(r, col, self._pos)

    def pr(self, x):
        """区间 + 整行：行副本，未命中 ``undefined``。"""
        cols = self.columns
        r = self.pick(x)
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return _U if r is None else dict(r)
        return _U if r is None else _row_dict(r, cols)

    def pva(self, x, col):
        """区间 + 列 + ``all``：命中的所有列值（跳过 ``None``），未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return [v for v in (r.get(col) for r in self.pick_all(x))
                    if v is not None]
        pos = self._pos
        return [v for v in (_cell(r, col, pos) for r in self.pick_all(x))
                if v is not None]

    def pra(self, x):
        """区间 + 整行 + ``all``：命中行的副本列表，未命中 ``[]``。"""
        cols = self.columns
        if cols is None:          # dict 行：保留 dict 行的直接取值路径
            return [dict(r) for r in self.pick_all(x)]
        return [_row_dict(r, cols) for r in self.pick_all(x)]

    def spec(self):
        """返回描述当前区间索引配置的规格元组。"""
        return ("range", self.key, self.mode, self.strategy, self.hi)


class _RangeIndexDict(RangeIndex):
    """Fast interval-index path for dict rows with known row shape."""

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
    """Validate ``[column_names, rows]`` and return names and data rows."""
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
    """Choose dict or CSV row shape and return ``(columns, rows, positions)``."""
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
    """Freeze the row container and recursively snapshot built-in values."""
    return _FrozenList(_freeze_value(row) for row in rows)


class Table:
    """Hold a frozen row snapshot and lazily cache hash and interval indexes."""

    def __init__(self, rows, keep_rows=True):
        """规范化并冻结行快照，初始化索引缓存和生命周期锁。"""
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

    def _index_for(self, ck, build):
        """Return a cached index, coordinating only this cache key's build."""
        with self._lock:
            cached = self._indexes.get(ck)
            if cached is not None:
                return cached
            if self._release_requested or self._rows is None:
                raise RuntimeError("Table 行数据已释放，不能再构建索引")
            entry = self._build_locks.get(ck)
            if entry is None:
                entry = self._build_locks[ck] = {"lock": RLock(), "users": 0}
            # Count both the builder and waiters before they can block on the per-key lock.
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
        """校验查找策略并返回按配置缓存的哈希索引。"""
        if mode not in ("strict", "loose"):
            raise ValueError("mode 必须是 'strict' 或 'loose'，得到 %r" % (mode,))
        if strategy not in ("one", "first", "all"):
            raise ValueError(
                "strategy 必须是 'one' / 'first' / 'all'，得到 %r" % (strategy,))
        ck = ("hash", _key_id(key), mode, strategy, None)
        cls = Index if self.columns is not None else _IndexDict
        return self._index_for(ck, lambda: cls(self, key, mode, strategy))

    def range(self, key, hi, mode="strict", strategy="one"):
        """区间索引（按 ``(key, hi, mode, strategy)`` 幂等）。"""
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
            # The cache is only mutated under this lock; take a short snapshot so fallback matching does not hold the lifecycle lock while scanning.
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
        """返回当前保留的行数，释放后长度为零。"""
        with self._lock:
            return 0 if self._rows is None else len(self._rows)

    def __repr__(self):
        """生成包含行数与缓存索引数的简要表示。"""
        with self._lock:
            return "<dcg.Table rows=%r indexes=%d>" % (
                0 if self._rows is None else len(self._rows), len(self._indexes))


class _BoundTable(Table):
    """Provide per-binding index slots without modifying the shared table."""

    def __init__(self, table):
        """建立共享表引用及本绑定专用的结果槽映射。"""
        self._table = table
        self._slots = {}

    def __getattribute__(self, name):
        """优先读取绑定槽位，其余属性委托给共享表。"""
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
        """将绑定槽属性存于本地，其余赋值转发至共享表。"""
        if name in ("_table", "_slots"):
            object.__setattr__(self, name, value)
        elif name.startswith("s") and name[1:].isdigit():
            self._slots[name] = value
        else:
            setattr(self._table, name, value)


def _as_table(v):
    """原样返回 Table 输入，否则将值封装为 Table。"""
    if isinstance(v, Table):
        return v
    return Table(v)


def _spec_parts(spec):
    """Return index parameters from a tuple or named mapping."""
    if isinstance(spec, dict):
        return (spec.get("kind", "hash"), spec["key"], spec.get("mode", "strict"),
                spec.get("strategy", "one"), spec.get("hi"))
    return spec


def prepare(specs, tables, release=True):
    """Build requested indexes and bind ordered specs to isolated table views."""
    bound = {}
    for i, spec in enumerate(specs):
        kind, key, mode, strategy, hi = _spec_parts(spec)
        name = spec["table"] if isinstance(spec, dict) else None
        if name is None:
            raise TypeError("规格缺少表名")
        if name not in tables:
            # 与 `_tm` 同口径：缺表要说清注入了什么，别甩裸 `KeyError`。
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
    """Normalize injected tables and bind index slots without releasing rows."""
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
    """Bind specs to existing indexes, reporting any missing index."""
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
