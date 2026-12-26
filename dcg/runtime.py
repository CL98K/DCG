"""DCG 表达式运行时：实现值语义、内置函数与可选加速回退。"""

import base64
import functools
import inspect
import json
import math
import random
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from decimal import (
    Decimal as _DEC,
    InvalidOperation as _INVALID_OP,
    ROUND_HALF_EVEN as _ROUND_HALF_EVEN,
    localcontext as _localctx,
)
from .value_shapes import _FrozenList as FrozenList


def _ja(value):
    """JSON-array shape, including DCG's immutable Table list wrapper."""
    return type(value) is list or type(value) is tuple or isinstance(value, FrozenList)


def _jo(value):
    """JSON-object shape, including DCG's immutable Table dict wrapper."""
    return type(value) is dict or isinstance(value, MappingProxyType)


def _jsonable(value):
    """Convert DCG immutable wrappers to JSON encoder native containers."""
    if isinstance(value, FrozenList):
        return [_jsonable(item) for item in value]
    if isinstance(value, MappingProxyType):
        return {key: _jsonable(item) for key, item in value.items()}
    if type(value) is list:
        return [_jsonable(item) for item in value]
    if type(value) is dict:
        return {key: _jsonable(item) for key, item in value.items()}
    if type(value) is tuple:
        return [_jsonable(item) for item in value]
    return value

# 模块级 `_M` 别名减少 helper 访问 `math.sqrt` 和 `math.pow` 的开销。
_M = math
# `_INF` 与 `_NINF` 提供非有限值比较常量，避免 `_S`/`_N` 调用 `isinf`。
_INF = float("inf")
_NINF = -_INF

# ---------------------------------------------------- 可选 Rust 加速后端（双活）
try:  # pragma: no cover - 取决于本机是否编译过扩展
    from ._accel import _accel as _ACC
except Exception:  # noqa: BLE001 - 缺扩展是正常路径，绝不能影响 import
    _ACC = None

#: 按实际导出符号判断能力；不同平台的预编译扩展可能落后于源码。
_CAP = frozenset(n for n in dir(_ACC) if not n.startswith("__")) if _ACC is not None else frozenset()

#: 每个可选算子单独设标志，避免旧扩展缺少符号时触发 `AttributeError`。
_HAS_AV = "av" in _CAP
_HAS_CL = "cl" in _CAP
_HAS_DS = "ds" in _CAP
_HAS_DU = "du" in _CAP
_HAS_EU = "eu" in _CAP
_HAS_FB = "fb" in _CAP
_HAS_FGI = "fgi" in _CAP
_HAS_FMS = "fms" in _CAP
_HAS_FNM = "fnm" in _CAP
_HAS_MN = "mn" in _CAP
_HAS_MX = "mx" in _CAP
_HAS_PGI = "pgi" in _CAP
_HAS_TMS = "tms" in _CAP
_HAS_UD = "ud" in _CAP
_HAS_UE = "ue" in _CAP
_HAS_ZP = "zp" in _CAP

#: Rust 仅处理两列且每列至少 192 个元素；更宽的输入实测收益不足以抵消调用成本。
_ZP_MIN = 192
_ZP_COLS = 2


#: Rust 仅处理 `$formatInteger` 的十进制掩码图样。
_FGI_ALPHA = frozenset(("A", "a", "I", "i", "w", "W", "Ww"))


#: Rust 克隆门槛按容器种类和本层宽度区分；元素类型会显著影响收益，因此按保守情况设定。
_CL_MIN_DICT = 2
_CL_MIN_SEQ = 8


#: `$min`/`$max`/`$average` 的门槛是有意折中，不是单一交叉点。



class _Undef:
    """Undefined sentinel that remains safe across optional-value chains."""
    __slots__ = ()

    def __bool__(self):
        """Treat the sentinel as false in conditional contexts."""
        return False

    def __repr__(self):
        """Expose the expression-language spelling for diagnostics."""
        return "undefined"

    def get(self, key, default=None):
        """让可选字段的安全取值链在缺失段后继续返回 undefined。"""
        return self


UNDEF = _Undef()

#: 产物里的短名（`from dcg.runtime import*` 一并导出）；与 `UNDEF` 是同一对象。
_U = UNDEF


def is_u(v):
    """Return whether a value is the singleton undefined sentinel."""
    return v is UNDEF


# ---------------------------------------------------------------- 辅助谓词
def _num(v):
    """JSONata 数值谓词：bool 不是 number，None(JSON null) 不是合法算术操作数。"""
    c = type(v)
    return c is int or c is float


def _tru(v):
    """JSONata truthiness：undefined、null、false、空值与零为假。"""
    if v is UNDEF or v is None or v is False:
        return False
    if v is True:
        return True
    c = type(v)
    if c is int or c is float:
        return v != 0
    if c is str:
        return v != ""
    try:
        return len(v) > 0
    except TypeError:
        return True


# ---------------------------------------------------------------- 二元算术


#: EAFP 将类型判定留在失败路径；模块级文案常量避免成功路径查表。
_ADD_MSG = "$add: 操作数必须是数值"
_SUB_MSG = "$subtract: 操作数必须是数值"
_MUL_MSG = "$multiply: 操作数必须是数值"
_DIV_MSG = "$divide: 操作数必须是数值"
_MOD_MSG = "$modulo: 操作数必须是数值"
_POW_MSG = "$power: 操作数必须是数值"


def _ad(a, b):
    """`+` 执行可用的 Python 加法，且仅在抛出 TypeError 时检查 undefined 或报错。"""
    try:
        return a + b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_ADD_MSG) from None


def _sb(a, b):
    """`-`。其余同 `_ad`。"""
    try:
        return a - b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_SUB_MSG) from None


def _ml(a, b):
    """`*`。其余同 `_ad`。"""
    try:
        return a * b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_MUL_MSG) from None


def _dv(a, b):
    """`/`。除数为 0 是 undefined，不是异常。"""
    try:
        return a / b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_DIV_MSG) from None
    except ZeroDivisionError:
        return UNDEF


def _md(a, b):
    """`%`。除数为 0 是 undefined。"""
    try:
        return a % b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_MOD_MSG) from None
    except ZeroDivisionError:
        return UNDEF


def _pg(a, b):
    """`^`。非数值与负底数的非整数次幂都是 undefined（不是异常）。"""
    try:
        return a ** b
    except TypeError:
        if a is UNDEF or b is UNDEF:
            return UNDEF
        raise TypeError(_POW_MSG) from None
    except (ZeroDivisionError, OverflowError, ValueError):
        return UNDEF


# ---------------------------------------------------------------- 拼接 / 逻辑
def _cc(a, b):
    """`&` 将 undefined 当空串，并将 null 转成 `'null'`。"""
    try:
        r = a + b
    except TypeError:
        pass
    else:
        if type(r) is str:
            return r
    sa = _S(a)
    sb = _S(b)
    # 拼接时将 `_S` 对 NaN 或 Infinity 返回的 undefined 按空串处理。
    return ("" if sa is UNDEF else sa) + ("" if sb is UNDEF else sb)


def _and(a, b):
    """`and` 将 undefined 操作数按假处理并始终返回布尔值。"""
    return bool(_tru(a) and _tru(b))


def _or(a, b):
    """`or`：恒返回布尔，undefined 操作数按假计（`false or miss` 得 `False`）。"""
    return bool(_tru(a) or _tru(b))


def _nt(a):
    """Negate truthiness while preserving undefined propagation."""
    if a is UNDEF:
        return UNDEF
    return not _tru(a)


def _neg(a):
    """一元 `-`：EAFP —— 上来就取负，只有 Python 抛 `TypeError` 才落 undefined。"""
    try:
        return -a
    except TypeError:
        return UNDEF


def _co(c, a, b):
    """`c ? a : b` 在 c 为 undefined 时返回 undefined，否则按真值选择分支。"""
    if c is UNDEF:
        return UNDEF
    return a if _tru(c) else b


def _pos(a):
    """一元 `+`：EAFP —— 上来就取正，只有 Python 抛 `TypeError` 才落 undefined。"""
    try:
        return +a
    except TypeError:
        return UNDEF


# ---------------------------------------------------------------- 比较
def _eq(a, b):
    """`=` / `in` 在任一侧为 undefined 或 bool 类型不匹配时返回 False。"""
    if a is UNDEF or b is UNDEF:
        return False
    ca, cb = type(a), type(b)
    if (ca is bool) != (cb is bool):
        return False
    return a == b


def _ne(a, b):
    """Return the inverse of the runtime equality predicate."""
    return not _eq(a, b)


def _cmp_ok(a, b):
    """判断 `< <= > >=` 的操作数是否同为数值或同为字符串。"""
    if a is UNDEF or b is UNDEF:
        return False
    ca, cb = type(a), type(b)
    if (ca is int or ca is float) and (cb is int or cb is float):
        return True
    return ca is str and cb is str


#: 四个比较算子各自内联同域判定以避免额外调用。


def _lt(a, b):
    """`<`。EAFP：能比较就直接返回，`TypeError`（类型不可比/含 undefined）落 undefined。"""
    try:
        return a < b
    except TypeError:
        return UNDEF


def _le(a, b):
    """`<=`。EAFP：能比较就直接返回，`TypeError`（类型不可比/含 undefined）落 undefined。"""
    try:
        return a <= b
    except TypeError:
        return UNDEF


def _gt(a, b):
    """`>`。EAFP：能比较就直接返回，`TypeError`（类型不可比/含 undefined）落 undefined。"""
    try:
        return a > b
    except TypeError:
        return UNDEF


def _ge(a, b):
    """`>=`。EAFP：能比较就直接返回，`TypeError`（类型不可比/含 undefined）落 undefined。"""
    try:
        return a >= b
    except TypeError:
        return UNDEF


def _in(a, b):
    """`in` 在任一侧为 undefined 时返回 False，并按 JSONata 相等语义判断包含关系。"""
    if a is UNDEF or b is UNDEF:
        return False
    c = type(b)
    if _ja(b):
        return any(_eq(a, x) for x in b)
    return _eq(a, b)


# ---------------------------------------------------------------- 字符串函数
def _S(v):
    """`$string` 将值转换为与 JSONata `JSON.stringify` 对齐的字符串。"""
    if v is UNDEF:
        return ""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    c = type(v)
    if c is str:
        return v
    if c is int:
        return str(v)
    if c is float:
        if v != v or v in (_INF, _NINF):
            return UNDEF
        av = abs(v)
        if av >= 1e21 or (av != 0.0 and av < 1e-6):
            # JS 的 Number#toString 在这两个区间分别使用 `1e+21` 与 `1e-7` 形式。
            m, _, e = repr(v).partition("e")
            if e:
                n = int(e)
                if m.endswith(".0"):
                    m = m[:-2]
                return "%se%s%d" % (m, "+" if n > 0 else "-", abs(n))
        if v.is_integer():
            return str(int(v))
        s = repr(float(f"{v:.15g}"))
        if "e" in s:
            # JS 将 `1e-05` 写成 `0.00001`，因此用 Decimal 展开为定点形式。
            s = format(_DEC(s), "f")
        return s
    if _ja(v) or _jo(v):
        try:
            return json.dumps(_jsonable(v), separators=(",", ":"), ensure_ascii=False,
                              allow_nan=False, default=_S)
        except (TypeError, ValueError):
            return UNDEF
    return str(v)


def _up(s):
    """`$uppercase` 调用 `.upper`，并将 `AttributeError` 转为 undefined。"""
    try:
        return s.upper()
    except AttributeError:
        return UNDEF


def _lo(s):
    """`$lowercase`：EAFP，理由同 `_up`。"""
    try:
        return s.lower()
    except AttributeError:
        return UNDEF


_WS_RE = re.compile(r"[ \t\n\r]+")


def _tm(s):
    """`$trim` 去除首尾空白并将内部连续空白压成一个空格。"""
    try:
        r = _WS_RE.sub(" ", s)
        if r[:1] == " ":
            r = r[1:]
        if r[-1:] == " ":
            r = r[:-1]
        return r
    except TypeError:
        return UNDEF


def _ln(s):
    """`$length` 返回字符串、数组或对象的长度。"""
    try:
        return len(s)
    except TypeError:
        return UNDEF


def _ct(a):
    """`$count` 对数组返回元素个数，对其他非 undefined 值返回 1。"""
    if a is UNDEF:
        return UNDEF
    c = type(a)
    if _ja(a):
        return len(a)
    return 1


def _sp(s, sep, limit=UNDEF):
    """`$split(str, separator[, limit])` 按分隔符切分字符串并可限制结果数。"""
    if s is UNDEF or s is None:
        return UNDEF
    if sep is UNDEF or sep is None:
        sep = ""
    if type(s) is not str or type(sep) is not str:
        return UNDEF
    if limit is UNDEF:
        n = -1                           # 不限
    elif type(limit) is bool or not _num(limit):
        return UNDEF                     # 非数值 limit：1.8 报签名错
    else:
        n = int(limit)
        if n < 0:
            return UNDEF                 # 1.8：D3020 limit 必须是正数
    parts = list(s) if not sep else s.split(sep)   # 空分隔符 = 按字符切
    return parts if n < 0 else parts[:n]


def _jn(a, sep=UNDEF):
    """Join scalar or array items after dropping nullish values."""
    # `sep` 可省且默认空串，避免单参数 `$join` 调用泄漏 Python 参数错误。
    if a is UNDEF or a is None:
        return UNDEF
    if sep is UNDEF or sep is None:
        sep = ""
    if not _ja(a):
        a = [a]
    parts = []
    ap = parts.append
    ex = parts.extend
    for x in a:
        if x is UNDEF or x is None:
            continue
        c = type(x)
        if _ja(x):
            ex(_S(y) for y in x if y is not UNDEF and y is not None)
        else:
            t = _S(x)
            # 拼接时将 `_S` 对 NaN 或 Infinity 返回的 undefined 按空串处理。
            ap("" if t is UNDEF else t)
    return sep.join(parts)


def _ss(s, start, length=UNDEF):
    """`$substring(str, start[, length])` 按起点和可选长度截取字符串。"""
    if type(s) is not str:
        return UNDEF                     # 1.8 对非字符串报 T0410
    try:
        st = int(start)                  # JS 的 ToIntegerOrInfinity：向零截断
    except (TypeError, ValueError):
        return UNDEF
    n = len(s)
    if n + st < 0:
        st = 0
    if length is UNDEF:
        return s[st:] if st >= 0 else s[n + st:]
    try:
        ln = int(length)
    except (TypeError, ValueError):
        return UNDEF
    if ln <= 0:
        return ""
    end = st + ln if st >= 0 else n + st + ln
    return s[st:end]


def _ix(s, sub):
    """`$indexOf` 返回子串在字符串中的首个位置。"""
    if sub is UNDEF or sub is None:
        return UNDEF
    try:
        return s.find(_S(sub))
    except AttributeError:
        return UNDEF


def _cn(a, b):
    """`$contains` 对字符串使用包含查找，对数组使用 `_eq` 逐项比较。"""
    if a is UNDEF or b is UNDEF:
        return UNDEF
    try:
        return b in a
    except TypeError:
        pass
    if _ja(a):
        return any(_eq(b, x) for x in a)
    return False


# ---------------------------------------------------------------- 数值函数
_NUM_RE = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?$")
#: `$number` 接受十六进制、二进制和八进制前缀，并按对应基数解析。
_RADIX_RE = re.compile(r"^0([xX])([0-9a-fA-F]+)\s*$|^0([bB])([01]+)\s*$|^0([oO])([0-7]+)\s*$")


def _N(v):
    """`$number` 将无法转换的值映射到 undefined。"""
    # 先用类型恒等判断处理数值输入，避免经过较慢的 isinstance 链。
    c = type(v)
    if c is int:
        return v
    if c is float:
        return UNDEF if (v != v or v in (_INF, _NINF)) else v
    if v is UNDEF:
        return UNDEF
    if v is None:
        return UNDEF                  # 1.8：T0410，DCG 按"非法入参 -> undefined"
    if c is bool:
        return 1 if v else 0
    if c is str:
        if not _NUM_RE.match(v):
            m = _RADIX_RE.match(v)
            if m is None:
                return UNDEF
            # `int(s, base)` 直接支持任意精度的带基数整数转换。
            hex_s, bin_s, oct_s = m.group(2), m.group(4), m.group(6)
            if hex_s is not None:
                return int(hex_s, 16)
            if bin_s is not None:
                return int(bin_s, 2)
            return int(oct_s, 8)
        f = float(v)
        return int(f) if f.is_integer() else f
    return UNDEF


def _B(v):
    """`$boolean` 使用 `_tru` 的真值表并原样传播 undefined。"""
    if v is UNDEF:
        return UNDEF
    return _tru(v)


def _ab(v):
    """Return absolute value, mapping unsupported inputs to undefined."""
    try:
        return abs(v)
    except TypeError:
        return UNDEF


def _fl(v):
    """Apply floor while converting invalid numeric inputs to undefined."""
    try:
        return _M.floor(v)
    except TypeError:
        return UNDEF
    except (ValueError, OverflowError):
        # 将 NaN 和正负无穷导致的转换异常映射为 undefined。
        return UNDEF


def _ce(v):
    """Apply ceiling while converting invalid numeric inputs to undefined."""
    try:
        return _M.ceil(v)
    except TypeError:
        return UNDEF
    except (ValueError, OverflowError):
        return UNDEF


#: `$round` 缓存 `p -> Decimal(1).scaleb(-p)` 的量子，避免慢路径重复计算。
_RO_Q = {}


def _ro(v, p=0):
    """`$round` 使用十进制银行家舍入，快路径按 `repr(v)` 的数字串处理且保留 Decimal 兜底。"""
    if v is UNDEF:
        return UNDEF
    try:
        p = int(p)
    except (TypeError, ValueError):
        return UNDEF
    t = type(v)
    try:
        # 整数且 p>=0 无需舍入，但仍须遵守 Decimal 上下文的 28 位精度边界。
        if t is int and p >= 0:
            if v and len(str(abs(v))) + p > 28:
                return UNDEF
            f = float(v)
            return f if p > 0 else int(f)
        # 有限浮点数且精度处于范围内时，用十进制短表示执行快路径舍入。
        if t is float and 0 <= p <= 22 and -1e20 < v < 1e20 and v == v:
            s = repr(v)
            neg = s[0] == "-"
            if neg:
                s = s[1:]
            if "." in s and "e" not in s:
                ip, _, fp = s.partition(".")
                cut = len(ip) + p
                # 超过 Decimal 默认 28 位上下文精度时抛 InvalidOperation 并返回 undefined。
                if cut > 28:
                    raise _INVALID_OP
                if len(fp) <= p:
                    return v
                digits = ip + fp
                keep = digits[:cut] or "0"
                rest = digits[cut:]
                c = rest[0]
                if c > "5":
                    up = True
                elif c < "5":
                    up = False
                elif rest[1:].strip("0"):
                    # 截断点后存在非零位表示严格大于一半，应进位。
                    up = True
                else:
                    # 恰好一半时按银行家舍入取偶。
                    up = (ord(keep[-1]) - 48) & 1
                if up:
                    keep = str(int(keep) + 1)
                if p == 0:
                    n = int(keep)
                    return -n if neg else n
                if len(keep) <= p:
                    keep = "0" * (p + 1 - len(keep)) + keep
                txt = keep[:-p] + "." + keep[-p:]
                return float("-" + txt) if neg else float(txt)
        q = _RO_Q.get(p)
        if q is None:
            q = _DEC(1).scaleb(-p)  # 1e-p：p=0 -> 1, p=2 -> 0.01
            if -64 <= p <= 64 and len(_RO_Q) < 256:
                _RO_Q[p] = q
        # 慢路径在 p==0 时扩大精度以保留精确整数，p!=0 时沿用 28 位边界并将 InvalidOperation 映射为 undefined。
        d = _DEC(str(v))
        need = 28
        if p == 0:
            tt = d.as_tuple()
            need = len(tt.digits) + max(tt.exponent, 0) + 10
        if need > 28:
            with _localctx() as ctx:
                ctx.prec = need
                r = d.quantize(q, rounding=_ROUND_HALF_EVEN)
        else:
            r = d.quantize(q, rounding=_ROUND_HALF_EVEN)
        f = float(r)
        return f if p > 0 else int(f)
    except (TypeError, ValueError, ArithmeticError):
        return UNDEF


def _sq(v):
    """Compute square root with narrow numeric and domain-error handling."""
    # 数值输入只捕获 ValueError，以减少 `math.sqrt` 类型检查的额外开销。
    c = type(v)
    if c is int or c is float:
        try:
            return _M.sqrt(v)
        except ValueError:
            return UNDEF
    if c is bool or v is UNDEF:
        return UNDEF
    try:
        return _M.sqrt(v)
    except (TypeError, ValueError):
        return UNDEF


def _pw(a, b):
    """Raise a value to a power through the shared math backend."""
    try:
        return _M.pow(a, b)
    except TypeError:
        return UNDEF
    except (OverflowError, ValueError):
        return UNDEF


# ---------------------------------------------------------------- 数组 / 下标
def _ar(*items):
    """数组字面量会跳过 undefined。"""
    return [x for x in items if x is not UNDEF]


def _ob(pairs):
    """对象字面量会丢弃值为 undefined 的键。"""
    out = {}
    for k, v in pairs:
        if v is not UNDEF:
            out[k] = v
    return out


def _rl(vals):
    """位置行按字段声明顺序输出，并将 undefined 转为 None 以保留位置。"""
    return [None if v is UNDEF else v for v in vals]


def _ix_get(a, i):
    """`a[i]` 从容器按下标取值，缺失时返回 UNDEF，标量则始终返回自身。"""
    try:
        return a[i]
    except (IndexError, KeyError):
        return UNDEF
    except TypeError:
        # null 是值而非容器，因此下标访问失败时仍返回自身。
        if a is None:
            return None
        # 容器下标类型不合法时返回 UNDEF，标量下标访问失败时返回自身。
        return UNDEF if (_ja(a) or _jo(a) or isinstance(a, str)) else a


# ---------------------------------------------------- 字符串补充（A 类）
def _pd(v, n, c=" "):
    """`$pad(str, width[, char])` 按 width 符号决定右补或左补。"""
    if v is UNDEF or n is UNDEF or not _num(n):
        return UNDEF
    s = v if type(v) is str else _S(v)
    fill = c if type(c) is str and c else " "
    n = int(n)
    pad = abs(n) - len(s)
    if pad <= 0:
        return s
    if len(fill) > 1:
        fill = (fill * pad)[:pad]
    else:
        fill = fill * pad
    return s + fill if n > 0 else fill + s


def _sbb(v, t):
    """`$substringBefore(str, chars)` 在找不到分隔符时返回整个字符串。"""
    try:
        i = v.find(t)
    except (AttributeError, TypeError):
        return UNDEF
    return v if i < 0 else v[:i]


def _sba(v, t):
    """`$substringAfter(str, chars)`：找不到分隔符时返回**整个字符串**，理由同 `_sbb`。"""
    try:
        i = v.find(t)
    except (AttributeError, TypeError):
        return UNDEF
    return v if i < 0 else v[i + len(t):]


def _rp(v, pat, rep, limit=UNDEF):
    """`$replace(str, pattern, replacement[, limit])`：字符串模式，从左替换（EAFP）。"""
    try:
        if not pat:
            return v
        repl = rep if type(rep) is str else ("" if rep in (UNDEF, None) else _S(rep))
        return v.replace(pat, repl, int(limit) if _num(limit) else -1)
    except (AttributeError, TypeError):
        return UNDEF


def _b64e(v):
    """`$base64encode`：EAFP —— 直接编码，非字符串落异常返回 undefined。"""
    try:
        return base64.b64encode(v.encode("utf-8")).decode("ascii")
    except (AttributeError, UnicodeError):
        return UNDEF


def _b64d(v):
    """`$base64decode` 使用宽松解码并忽略非法字符。"""
    try:
        return base64.b64decode(v.encode("ascii"), validate=False).decode(
            "utf-8", "replace")
    except (AttributeError, ValueError, UnicodeError):
        return UNDEF


def _ue(v):
    """`$encodeUrlComponent`：EAFP —— 直接 quote，非字符串落异常返回 undefined。"""
    # 仅在扩展和算子可用且成功处理时使用 Rust，否则回退 quote 保留 Python 的编码与异常语义。
    if _ACC is not None and _HAS_UE:
        r = _ACC.ue(v)
        if r is not None:
            return r
    try:
        return urllib.parse.quote(v, safe="")
    except (AttributeError, TypeError):
        return UNDEF


def _ud(v):
    """`$decodeUrlComponent`：EAFP —— 直接 unquote，非法输入落异常返回 undefined。"""
    # 门控保持内联，仅对含百分号字符串调用可用扩展，其它输入走 Python 恒等路径。
    if _ACC is not None and _HAS_UD and type(v) is str and "%" in v:
        r = _ACC.ud(v)
        if r is not None:
            return r
    try:
        return urllib.parse.unquote(v, errors="strict")
    except (AttributeError, TypeError, UnicodeError):
        return UNDEF


#: `format()` 的 C 实现覆盖的基数及其类型码。
_FB_FMT = {2: "b", 8: "o", 10: "d", 16: "x"}

#: 冷门基数仅对绝对值至少 10⁶ 的数值尝试 Rust，避免小值的调用开销。
_FB_RUST_MIN = 10 ** 6


def _fb(v, radix=10):
    """`$formatBase(value[, radix])`：整数按基数 2..36。"""
    if not _num(v) or not _num(radix):
        return UNDEF
    # 链式有限性检查同时排除 ±inf 与 NaN；当前仅对值参数应用此规则。
    if type(v) is float and not (-_INF < v < _INF):
        return UNDEF
    n, r = int(v), int(radix)
    if not 2 <= r <= 36:
        return UNDEF
    # 十进制是默认基数，直接转字符串省去格式码查找。
    if r == 10:
        return str(n)
    spec = _FB_FMT.get(r)
    if spec is not None:
        # `format()` 自己带负号，不必先取 abs 再补 "-"。
        return format(n, spec)
    # 优先使用 C 格式码，并仅对大值的冷门基数调用 Rust 以避免固定调用成本。
    if _ACC is not None and _HAS_FB and (n >= _FB_RUST_MIN or n <= -_FB_RUST_MIN):
        # `None` 回退约定：Rust 对超过 i128 的整数返回 `None`，落回下面的 divmod。
        got = _ACC.fb(n, r)
        if got is not None:
            return got
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    neg, n, out = n < 0, abs(n), ""
    while n:
        n, m = divmod(n, r)
        out = digits[m] + out
    return ("-" if neg else "") + (out or "0")


_FNM_DEFAULTS = {
    "decimal-separator": ".",
    "grouping-separator": ",",
    "exponent-separator": "e",
    "infinity": "Infinity",
    "minus-sign": "-",
    "NaN": "NaN",
    "percent": "%",
    "per-mille": "\u2030",
    "zero-digit": "0",
    "digit": "#",
    "pattern-separator": ";",
}


def _fnm_props(options):
    """Overlay valid option strings onto the numeric-format defaults."""
    p = dict(_FNM_DEFAULTS)
    if _jo(options):
        for k in p:
            val = options.get(k, UNDEF)
            if type(val) is str and len(val) >= 1:
                p[k] = val
    return p


def _fnm_family(zero_digit):
    """`zero-digit` 起的 10 个连续码点（`decimalDigitFamily`）。"""
    return [chr(ord(zero_digit) + i) for i in range(10)]


def _fnm_split_parts(sub, props, active):
    """`splitParts`：切出前缀/整数图/小数图/指数图/后缀。"""
    n = len(sub)
    exp_sep = props["exponent-separator"]
    dec_sep = props["decimal-separator"]

    def _is_active(ch):
        """Identify pattern characters that contribute numeric structure."""
        return ch in active and ch != exp_sep

    pre = 0
    while pre < n and not _is_active(sub[pre]):
        pre += 1
    last = n - 1
    while last >= 0 and not _is_active(sub[last]):
        last -= 1
    active_part = sub[pre:last + 1]
    exp_pos = sub.find(exp_sep, pre)
    if exp_pos == -1 or exp_pos > last + 1:
        mantissa = active_part
        epat = None
    else:
        mantissa = sub[pre:exp_pos]
        epat = sub[exp_pos + 1:last + 1]
    dpos = mantissa.find(dec_sep)
    if dpos == -1:
        ipat = mantissa
        fpat = sub[last + 1:]
    else:
        ipat = mantissa[:dpos]
        fpat = mantissa[dpos + 1:]
    return {"prefix": sub[:pre], "suffix": sub[last + 1:], "active": active_part,
            "mantissa": mantissa, "epat": epat, "ipat": ipat, "fpat": fpat,
            "sub": sub}


def _fnm_validate(parts, props, fam, active):
    """校验格式片段并返回错误码，合法时返回 None。"""
    sub = parts["sub"]
    dec = props["decimal-separator"]
    grp = props["grouping-separator"]
    pct = props["percent"]
    pm = props["per-mille"]
    digit = props["digit"]
    err = None
    if sub.find(dec) != sub.rfind(dec):
        err = "D3081"
    if sub.find(pct) != sub.rfind(pct):
        err = "D3082"
    if sub.find(pm) != sub.rfind(pm):
        err = "D3083"
    if sub.find(pct) != -1 and sub.find(pm) != -1:
        err = "D3084"
    if not any(ch in fam or ch == digit for ch in parts["mantissa"]):
        err = "D3085"
    if any(ch not in active for ch in parts["active"]):
        err = "D3086"
    dpos = sub.find(dec)
    if dpos != -1:
        if (dpos > 0 and sub[dpos - 1] == grp) or \
                (dpos + 1 < len(sub) and sub[dpos + 1] == grp):
            err = "D3087"
    elif parts["ipat"].endswith(grp):
        err = "D3088"
    if sub.find(grp + grp) != -1:
        err = "D3089"
    opt = parts["ipat"].find(digit)
    if opt != -1 and any(ch in fam for ch in parts["ipat"][:opt]):
        err = "D3090"
    opt = parts["fpat"].rfind(digit)
    if opt != -1 and any(ch in fam for ch in parts["fpat"][opt:]):
        err = "D3091"
    if parts["epat"] and (sub.find(pct) != -1 or sub.find(pm) != -1):
        err = "D3092"
    if parts["epat"] is not None and \
            (not parts["epat"] or any(ch not in fam for ch in parts["epat"])):
        err = "D3093"
    return err


def _fnm_positions(part, ipat, props, fam):
    """`getGroupingPositions`：每个分隔符左/右侧数字位数。"""
    grp = props["grouping-separator"]
    digit = props["digit"]
    to_left = part is not ipat
    out = []
    gp = part.find(grp)
    while gp != -1:
        seg = part[:gp] if to_left else part[gp:]
        out.append(sum(1 for ch in seg if ch in fam or ch == digit))
        gp = ipat.find(grp, gp + 1)
    return out


def _fnm_analyse(parts, props, fam):
    """分析格式片段，计算补零、分组与指数参数。"""
    grp = props["grouping-separator"]
    digit = props["digit"]
    ipat = parts["ipat"]
    fpat = parts["fpat"]
    ipos = _fnm_positions(ipat, ipat, props, fam)
    fpos = _fnm_positions(fpat, ipat, props, fam)

    def _regular(indexes):
        """Return a repeating grouping width, or zero when irregular."""
        if not indexes:
            return 0
        factor = 0
        for x in indexes:
            factor = math.gcd(factor, x)
        if factor <= 0:
            return 0
        for i in range(1, len(indexes) + 1):
            if i * factor not in indexes:
                return 0
        return factor

    min_int = sum(1 for ch in ipat if ch in fam)
    scaling = min_int
    min_frac = sum(1 for ch in fpat if ch in fam)
    max_frac = sum(1 for ch in fpat if ch in fam or ch == digit)
    has_exp = parts["epat"] is not None
    if min_int == 0 and max_frac == 0:
        if has_exp:
            min_frac = 1
            max_frac = 1
        else:
            min_int = 1
    if has_exp and min_int == 0 and digit in ipat:
        min_int = 1
    if min_int == 0 and min_frac == 0:
        min_frac = 1
    min_exp = 0
    if has_exp:
        min_exp = sum(1 for ch in parts["epat"] if ch in fam)
    return {"ipos": ipos, "regular": _regular(ipos), "min_int": min_int,
            "scaling": scaling, "prefix": parts["prefix"], "fpos": fpos,
            "min_frac": min_frac, "max_frac": max_frac, "min_exp": min_exp,
            "suffix": parts["suffix"], "picture": parts["sub"]}


def _fnm_round(arg, precision):
    """`round(arg, precision)`：十进制移位 + 半偶整数化 + 复位。"""
    try:
        d = _DEC(repr(float(arg)))
    except (ValueError, ArithmeticError, TypeError):
        return None
    if precision:
        d = d.scaleb(int(precision)).to_integral_value(rounding="ROUND_HALF_EVEN")
        d = d.scaleb(-int(precision))
    else:
        d = d.to_integral_value(rounding="ROUND_HALF_EVEN")
    f = float(d)
    return 0.0 if f == 0 else f


def _fnm_fixed(value, dp, props, fam):
    """格式化绝对值并映射数字族，始终使用定点格式。"""
    a = abs(float(value))
    try:
        txt = "%.*f" % (int(dp), a)
    except (ValueError, TypeError):
        return None
    zero = props["zero-digit"]
    if zero != "0":
        out = []
        for ch in txt:
            out.append(fam[ord(ch) - 48] if "0" <= ch <= "9" else ch)
        txt = "".join(out)
    return txt


def _fnm_rust_ok(parts, info):
    """判断图样是否属于 Rust `fnm` 支持的纯数字窄域。"""
    if parts["epat"] is not None:
        return False
    if parts["prefix"] or parts["suffix"]:
        return False
    if _FNM_DEFAULTS["digit"] in parts["fpat"]:
        return False
    if info["fpos"]:
        return False
    if info["ipos"]:
        return info["regular"] == 3
    return info["regular"] == 0


#: `$formatNumber` 按原始图样与 11 个规范化 option 属性组成缓存键，并共享只读解析结果，容量达 256 时整体清空。
_FNM_CACHE = {}
_FNM_CACHE_MAX = 256

#: `_FNM_CACHE.get` 的缺省哨兵：必须与「缓存了 False（非法图样）」区分开。
_FNM_MISS = object()


def _fnm_parse(picture, options):
    """解析 `(picture, options)` 并返回解析属性，非法图样返回 `False`。"""
    props = _fnm_props(options)
    fam = _fnm_family(props["zero-digit"])
    dec = props["decimal-separator"]
    grp = props["grouping-separator"]
    active = set(fam) | {dec, props["exponent-separator"], grp,
                         props["digit"], props["pattern-separator"]}
    subs = picture.split(props["pattern-separator"])
    if len(subs) > 2:
        return False
    parts = [_fnm_split_parts(s, props, active) for s in subs]
    for pt in parts:
        if _fnm_validate(pt, props, fam, active) is not None:
            return False
    variables = [_fnm_analyse(pt, props, fam) for pt in parts]
    rust_ok = (options is UNDEF or options is None) and len(parts) == 1 and \
        _fnm_rust_ok(parts[0], variables[0])
    return props, fam, variables, rust_ok


def _fnm_opt_key(options):
    """将 `_fnm_props` 读取的 11 个解析属性按固定顺序组成规范化键。"""
    if options is UNDEF or options is None:
        return None
    p = _fnm_props(options)
    return (p["decimal-separator"], p["grouping-separator"],
            p["exponent-separator"], p["infinity"], p["minus-sign"],
            p["NaN"], p["percent"], p["per-mille"], p["zero-digit"],
            p["digit"], p["pattern-separator"])


def _fnm(v, picture, options=UNDEF):
    """`$formatNumber(value, picture[, options])` 按图样格式化数值并缓存解析结果。"""
    if type(v) is bool or type(picture) is not str:
        return UNDEF
    if not _num(v):
        return UNDEF
    key = (picture, _fnm_opt_key(options))
    hit = _FNM_CACHE.get(key, _FNM_MISS)
    if hit is _FNM_MISS:
        hit = _fnm_parse(picture, options)
        if len(_FNM_CACHE) >= _FNM_CACHE_MAX:
            _FNM_CACHE.clear()
        _FNM_CACHE[key] = hit
    if hit is False:
        return UNDEF
    props, fam, cached_vars, rust_ok = hit
    val = float(v)
    if val != val or val == _INF or val == _NINF:
        # 非有限数直接输出 NaN 或带符号 Infinity，避免后续指数缩放不收敛并满足后端有限值前提。
        if val != val:
            return props["NaN"]
        return props["minus-sign"] + props["infinity"] if val < 0 \
            else props["infinity"]
    if _ACC is not None and _HAS_FNM and rust_ok:
        # 解析图样并确认 Rust 支持范围后才调用可选加速后端。
        r = _ACC.fnm(v, picture, options)
        if r is not None:
            return r
    dec = props["decimal-separator"]
    grp = props["grouping-separator"]
    zero = props["zero-digit"]
    variables = list(cached_vars)
    if len(variables) == 1:
        copy = dict(variables[0])
        copy["ipos"] = list(copy["ipos"])
        copy["fpos"] = list(copy["fpos"])
        copy["prefix"] = props["minus-sign"] + copy["prefix"]
        variables.append(copy)
    pic = variables[0] if val >= 0 else variables[1]
    if props["percent"] in pic["picture"]:
        adjusted = val * 100.0
    elif props["per-mille"] in pic["picture"]:
        adjusted = val * 1000.0
    else:
        adjusted = val
    exponent = None
    if pic["min_exp"] == 0:
        mantissa = adjusted
    else:
        max_m = 10.0 ** pic["scaling"]
        min_m = 10.0 ** (pic["scaling"] - 1)
        mantissa = adjusted
        exponent = 0
        if mantissa != 0:
            while abs(mantissa) < min_m:
                mantissa *= 10.0
                exponent -= 1
            while abs(mantissa) > max_m:
                mantissa /= 10.0
                exponent += 1
    rounded = _fnm_round(mantissa, pic["max_frac"])
    if rounded is None:
        return UNDEF
    text = _fnm_fixed(rounded, pic["max_frac"], props, fam)
    if text is None:
        return UNDEF
    dpos = text.find(".")
    if dpos == -1:
        text += dec
    else:
        text = text[:dpos] + dec + text[dpos + 1:]
    while text[:1] == zero:
        text = text[1:]
    while text[-1:] == zero:
        text = text[:-1]
    dpos = text.find(dec)
    pad_left = pic["min_int"] - dpos
    pad_right = pic["min_frac"] - (len(text) - dpos - 1)
    if pad_left > 0:
        text = zero * pad_left + text
    if pad_right > 0:
        text += zero * pad_right
    dpos = text.find(dec)
    if pic["regular"] > 0:
        group = 1
        count = (dpos - 1) // pic["regular"]
        while group <= count:
            cut = dpos - group * pic["regular"]
            text = text[:cut] + grp + text[cut:]
            group += 1
    else:
        for pos in pic["ipos"]:
            cut = dpos - pos
            text = text[:cut] + grp + text[cut:]
            dpos += 1
    dpos = text.find(dec)
    for pos in pic["fpos"]:
        cut = pos + dpos + 1
        text = text[:cut] + grp + text[cut:]
    dpos = text.find(dec)
    if pic["picture"].find(dec) == -1 or dpos == len(text) - 1:
        text = text[:-1]
    if exponent is not None:
        etext = _fnm_fixed(exponent, 0, props, fam)
        if etext is None:
            return UNDEF
        gap = pic["min_exp"] - len(etext)
        if gap > 0:
            etext = zero * gap + etext
        text += props["exponent-separator"] + \
            (props["minus-sign"] if exponent < 0 else "") + etext
    return pic["prefix"] + text + pic["suffix"]


# ---------------------------------------------------- 数值/数组（A 类）
def _sum_type_msg(a):
    """`$sum` 的失败文案。"""
    if _jo(a):
        return ("$sum: 元素必须是数值（实参是整个对象，不是数组 —— 想对某一列求和请写 "
                "$sum($.列名)；`output.after` 里 `$` 是列字典时尤其如此）")
    return "$sum: 元素必须是数值"


def _sm(a):
    """`$sum(array)` 对数值求和、跳过 undefined，并对不可加值报错。"""
    # 先拦截字典输入，避免异常处理将类型错误静默吞掉。
    if _jo(a):
        raise TypeError(_sum_type_msg(a))
    try:
        xs = a
        try:
            return sum(xs)
        except TypeError:
            raise
    except TypeError:
        # 小概率路径：a 不可迭代（标量 / undefined / None）。
        try:
            if a is UNDEF:
                return UNDEF
            it = iter(a)
        except TypeError:
            # 标量实参：按单元素处理，加不上去就是类型错误。
            try:
                return a + 0
            except TypeError:
                raise TypeError("$sum: 元素必须是数值") from None
        total = 0
        for v in it:
            if v is UNDEF:
                continue
            try:
                total += v
            except TypeError:
                raise TypeError(_sum_type_msg(a)) from None
        return total

def _mn(a):
    """Scan values for the smallest comparable non-boolean element."""
    # 单遍扫描可避免重复遍历数组。
    c = type(a)
    if not _ja(a):
        # 标量按数组型形参规则提升为单元素数组。
        if a is UNDEF:
            return UNDEF
        a = (a,)
    if _ACC is not None and _HAS_MN and len(a) >= 24:
        # 仅在元素全为精确整数时使用与下方循环逐值等价的 Rust 实现。
        r = _ACC.mn(a)
        if r is not None:
            return r
    best = None
    found = False
    for v in a:
        if v is True or v is False or v is UNDEF:
            continue
        try:
            if not found or v < best:
                best = v
                found = True
        except TypeError:
            continue
    return best if found else UNDEF


def _mx(a):
    """Scan values for the largest comparable non-boolean element."""
    # 单遍扫描可避免重复遍历数组。
    c = type(a)
    if not _ja(a):
        # 标量提升规则与 `_mn` 相同。
        if a is UNDEF:
            return UNDEF
        a = (a,)
    if _ACC is not None and _HAS_MX and len(a) >= 24:
        # 加速条件与 `_mn` 相同。
        r = _ACC.mx(a)
        if r is not None:
            return r
    best = None
    found = False
    for v in a:
        if v is True or v is False or v is UNDEF:
            continue
        try:
            if not found or v > best:
                best = v
                found = True
        except TypeError:
            continue
    return best if found else UNDEF


def _av(a):
    """Average numeric elements in one pass, skipping undefined values."""
    # 单遍累加避免先过滤、校验再求和的三次遍历。
    c = type(a)
    if not _ja(a):
        # 标量提升规则与 `_mn` 相同。
        if a is UNDEF:
            return UNDEF
        a = (a,)
    if _ACC is not None and _HAS_AV and len(a) >= 24:
        # `_ACC.av` 仅对全为精确整数且总和不超过 2^53 的输入返回结果。
        r = _ACC.av(a)
        if r is not None:
            return r
    n = 0
    total = 0
    for v in a:
        if v is UNDEF:
            continue
        try:
            total += v
        except TypeError:
            return UNDEF
        else:
            tc = type(v)
            if tc is int or tc is float:
                n += 1
            else:
                return UNDEF
    return total / n if n else UNDEF


def _ap(a, b):
    """`$append` 将数组参数按数组处理、其他值按单元素处理，并将 undefined 当空。"""
    return _as_list(a) + _as_list(b)


def _as_list(v):
    """将非数组实参提升成数组，并把字符串、字典和标量作为单个元素处理。"""
    if v is UNDEF:
        return []
    if type(v) is list:
        return v
    if isinstance(v, FrozenList):
        return list(v)
    if type(v) is tuple:
        return list(v)
    return [v]


def _rv(a):
    """`$reverse` 将字符串视为单元素序列，而非字符序列。"""
    c = type(a)
    if _ja(a):
        return list(reversed(a))
    if a is UNDEF:
        return UNDEF
    return [a]


def _sort_merge(left, right, comp):
    """执行 `$sort` 比较器归并，并按比较结果选择左右元素。"""
    out = []
    ap = out.append
    i = j = 0
    nl = len(left)
    nr = len(right)
    while i < nl and j < nr:
        r = comp(left[i], right[j])
        if type(r) is bool:
            take = r
        else:
            try:
                take = r > 0
            except TypeError:
                # 其它返回类型按真值处理，以兼容旧行为。
                take = bool(r)
        if take:
            ap(right[j])
            j += 1
        else:
            ap(left[i])
            i += 1
    out.extend(left[i:])
    out.extend(right[j:])
    return out


def _sort_msort(xs, comp):
    """二分递归归并（1.8 `msort` 的逐行移植）；`len <= 1` 原样返回。"""
    n = len(xs)
    if n <= 1:
        return xs
    m = n // 2
    return _sort_merge(_sort_msort(xs[:m], comp), _sort_msort(xs[m:], comp), comp)


#: 仅在数组长度不超过 2048 时启用 `cmp_to_key`，更长输入沿用归并排序以避免键分配与额外反向比较成本。
_SO_FAST_N = 2048


class _NotBoolCmp(Exception):
    """比较器返回了非布尔值：`_so` 的 `cmp_to_key` 快路径整趟作废，回退归并。"""


def _so_bool_cmp(f):
    """将 `$sort` 的布尔比较器包装成 `cmp_to_key` 三值比较器并检查严格性。"""

    def g(x, y):
        """Evaluate both comparator directions and return a three-way order."""
        r = f(x, y)
        if r is True:
            if f(y, x):
                raise _NotBoolCmp
            return 1
        if r is False:
            return -1 if f(y, x) else 0
        if isinstance(r, (int, float)):
            # 数值比较器按符号排序，`$a - $b` 升序、`$b - $a` 降序。
            s = (r > 0) - (r < 0)
            if s > 0 and f(y, x) > 0:
                # 反向也判「a 在后」：不是严格序。整趟回退归并。
                raise _NotBoolCmp
            return s
        raise _NotBoolCmp
    return g


def _so(a, f=UNDEF):
    """`$sort` 稳定排序，严格比较器走 C 层快路径，其余情况使用归并排序。"""
    c = type(a)
    if not _ja(a):
        if a is UNDEF:
            return UNDEF
        a = (a,)
    if len(a) <= 1:
        return list(a)
    try:
        if f is UNDEF:
            return sorted(a)
        n = len(a)
        if n <= _SO_FAST_N:
            try:
                return sorted(a, key=functools.cmp_to_key(_so_bool_cmp(f)))
            except _NotBoolCmp:
                pass
        return _sort_msort(list(a), f)
    except TypeError:
        return UNDEF


#: 桶式去重签名最多递归 64 层，超过时退回线性扫描以限制成本并避免递归溢出。
_SIG_MAX_DEPTH = 64


def _sig(v, depth=0):
    """为 `$distinct` 桶式去重生成可哈希签名，并以 `_eq(v, w) is True` 推出签名相同。"""
    t = type(v)
    if t is str:
        return ("s", v)
    if t is bool or t is int or t is float:
        return ("n", v)
    if v is None:
        return ("z",)
    if v is UNDEF:
        return ("U",)
    if depth >= _SIG_MAX_DEPTH:
        return None
    if t is list or isinstance(v, FrozenList):
        parts = []
        for x in v:
            s = _sig(x, depth + 1)
            if s is None:
                return None
            parts.append(s)
        return ("L", tuple(parts))
    if t is tuple:
        parts = []
        for x in v:
            s = _sig(x, depth + 1)
            if s is None:
                return None
            parts.append(s)
        return ("T", tuple(parts))
    if t is dict or isinstance(v, MappingProxyType):
        # 可哈希键直接放入 frozenset，保留字典相等语义（例如 1 与 True 为同键）。
        parts = []
        for k, val in v.items():
            s = _sig(val, depth + 1)
            if s is None:
                return None
            parts.append((k, s))
        return ("D", frozenset(parts))
    if t is set or t is frozenset:
        parts = []
        for x in v:
            s = _sig(x, depth + 1)
            if s is None:
                return None
            parts.append(s)
        return ("S", frozenset(parts))
    return None


def _ds(a):
    """`$distinct` 按 `_eq` 等价语义稳定去重，并对容器签名分桶后逐项复核。"""
    c = type(a)
    if not _ja(a):
        return UNDEF if a is UNDEF else a
    if _ACC is not None and _HAS_DS and len(a) >= 8:
        # 全为精确整数时，Rust HashSet 去重与下方快路径逐值等价。
        r = _ACC.ds(a)
        if r is not None:
            return r
    out = []
    ap = out.append
    seen = set()
    bools = set()
    slow = []
    add = seen.add
    addb = bools.add
    buckets = {}
    degraded = False
    for v in a:
        t = type(v)
        if t is bool:
            # `_eq` 规定 bool 与非 bool 不相等，因此二者使用不同集合。
            if v in bools:
                continue
            ap(v)
            addb(v)
            continue
        if t is int or t is float:
            # 自身不等于自身表示 NaN，而 NaN 与任何值（包括自身）都不相等。
            if v != v:
                ap(v)
                slow.append(v)
                continue
        elif t is not str and v is not None:
            # 无可信签名时退回线性扫描，避免签名分桶改变相等语义。
            if not degraded:
                s = _sig(v)
                if s is None:
                    degraded = True
                else:
                    b = buckets.get(s)
                    if b is None:
                        buckets[s] = [v]
                        ap(v)
                    else:
                        for w in b:
                            if _eq(v, w) is True:
                                break
                        else:
                            b.append(v)
                            ap(v)
                    continue
            for w in out:
                if _eq(v, w) is True:
                    break
            else:
                ap(v)
                slow.append(v)
            continue
        if v in seen:
            continue
        if slow:
            for w in slow:
                if _eq(v, w) is True:
                    break
            else:
                ap(v)
                add(v)
            continue
        ap(v)
        add(v)
    return out


def _mg(objs):
    """`$merge` 合并对象数组，并在任一元素不是对象时返回 undefined。"""
    c = type(objs)
    if not _ja(objs):
        if objs is UNDEF:
            return UNDEF
        objs = (objs,)
    out = {}
    upd = out.update
    for o in objs:
        if o is UNDEF:
            continue
        try:
            upd(o)
        except (TypeError, ValueError):
            return UNDEF
    return out


def _ky(o):
    """`$keys` 从对象取键，并对数组元素的键按出现顺序去重。"""
    if o is UNDEF:
        return UNDEF
    c = type(o)
    if _jo(o):
        # 空对象转换为空序列后返回 undefined。
        return list(o.keys()) or UNDEF
    if _ja(o):
        out = []
        ap = out.append
        seen = set()
        for x in o:
            k = _ky(x)
            if k is UNDEF:
                continue
            for name in k:
                if name not in seen:
                    seen.add(name)
                    ap(name)
        return out or UNDEF
    return UNDEF


def _vl(o):
    """`$values`：EAFP —— 非对象没有 `values`，`AttributeError` 即 undefined。"""
    try:
        return list(o.values())
    except AttributeError:
        return UNDEF


def _lk(o, k):
    """`$lookup` 调用 `get` 取值，并将非对象的 `AttributeError` 转为 undefined。"""
    try:
        return o.get(k, UNDEF)
    except AttributeError:
        pass
    c = type(o)
    if _ja(o):
        out = []
        ap = out.append
        for x in o:
            v = _lk(x, k)
            if v is not UNDEF:
                ap(v)
        return out
    return UNDEF


def _sr(o):
    """`$spread` 将对象拆为单键对象、递归展开数组并原样保留标量。"""
    c = type(o)
    if _ja(o):
        out = []
        for v in o:
            r = _sr(v)
            if r is UNDEF:
                continue
            if _ja(r):
                out.extend(r)
            else:
                out.append(r)
        return out if out else UNDEF
    if _jo(o):
        if not o:
            return UNDEF
        out = [{k: v} for k, v in o.items()]
        return out[0] if len(out) == 1 else out
    if o is UNDEF:
        return UNDEF
    return o


def _sg(a, f=UNDEF):
    """`$single(array[, predicate])` 仅在筛选后恰有一个元素时返回该元素。"""
    c = type(a)
    if not _ja(a):
        if a is UNDEF:
            return UNDEF
        a = (a,)
    xs = [v for v in a if v is not UNDEF]
    if f is not UNDEF:
        xs = [v for i, v in enumerate(xs) if _tru(f(v, i))]
    return xs[0] if len(xs) == 1 else UNDEF


# ---------------------------------------------------- 高阶函数（B 类）
def _mp(a, f):
    """`$map(array, function($v,$i){...})` 会跳过回调返回的 undefined。"""
    if a is UNDEF:
        return UNDEF
    try:
        len(a)
    except TypeError:
        a = (a,)
    out = []
    ap = out.append
    for i, v in enumerate(a):
        r = f(v, i)
        if r is not UNDEF:
            ap(r)
    return out


def _fi(a, f):
    """`$filter` 先将标量提升为单元素数组，再执行谓词过滤。"""
    if a is UNDEF:
        return UNDEF
    try:
        len(a)
    except TypeError:
        a = (a,)
    try:
        return [v for i, v in enumerate(a) if _tru(f(v, i))]
    except TypeError:
        return UNDEF


def _rd(a, f, init=UNDEF):
    """`$reduce(array, function($acc,$v){...}[, init])`：逐元素折叠。"""
    c = type(a)
    if not _ja(a):
        return UNDEF
    n = len(a)
    if not n:
        return init
    if init is UNDEF:
        acc, start = a[0], 1
    else:
        acc, start = init, 0
    for i in range(start, n):
        acc = f(acc, a[i])
    return acc


def _ea(o, f):
    """`$each(obj, function($v,$k){...})`：按键值对回调。"""
    c = type(o)
    if _jo(o):
        items = list(o.items())
    elif _ja(o):
        items = list(enumerate(o))
    else:
        return UNDEF
    out = []
    for k, v in items:
        r = f(v, k)
        if r is not UNDEF:
            out.append(r)
    return out


def _sf(o, f):
    """`$sift(obj, function($v,$k){...})` 按谓词过滤对象键。"""
    try:
        return {k: v for k, v in o.items() if _tru(f(v, k))}
    except AttributeError:
        return UNDEF


def _gb(a, f):
    """`$groupby(array, function($v,$i){...})` 按回调键分组并丢弃返回 undefined 的元素。"""
    if a is UNDEF:
        return UNDEF
    try:
        len(a)
    except TypeError:
        a = (a,)
    out = {}
    for i, v in enumerate(a):
        k = f(v, i)
        if k is UNDEF:
            continue
        kk = _S(k)
        try:
            out.setdefault(kk, []).append(v)
        except TypeError:  # 键不可哈希（`_S` 对未知类型才可能发生）
            out.setdefault(str(kk), []).append(v)
    return out


# ---------------------------------------------------- 非确定函数（C 类）
class _Clock:
    """可替换时钟：``dcg.runtime.CLOCK.now_ms`` 返回 epoch 毫秒。"""

    def now_ms(self):
        """Return the current epoch time in milliseconds."""
        return int(time.time() * 1000)


class _RandomSource:
    """可替换随机源：``dcg.runtime.RANDOM``（注入固定源即可复跑证据）。"""

    def __init__(self):
        """Create an isolated pseudo-random generator."""
        self._r = random.Random()

    def random(self):
        """Return the next random float in the half-open unit interval."""
        return self._r.random()

    def shuffle(self, xs):
        """Return a shuffled copy without mutating the caller's sequence."""
        out = list(xs)
        self._r.shuffle(out)
        return out


CLOCK = _Clock()
RANDOM = _RandomSource()


def _nw():
    """`$now`：ISO 8601 UTC 毫秒时间戳。"""
    ms = CLOCK.now_ms()
    return (datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def _ms():
    """`$millis`：epoch 毫秒。"""
    return CLOCK.now_ms()


def _rn():
    """`$random`：`[0,1)` 浮点。"""
    return RANDOM.random()


def _sh(a):
    """`$shuffle(array)`：EAFP —— 直接交给随机源洗牌，标量落异常返回 undefined。"""
    try:
        return RANDOM.shuffle(a)
    except (TypeError, AttributeError):
        return UNDEF


def _RW(x):
    """将 `input.source="index"` 解包后的字典行容器按序转换为 values。"""
    try:
        return list(x.values())
    except AttributeError:
        return x


# ------------------------------------------------------------ 数据级钩子守卫
_HOOK_HINT = "钩子必须返回数据本身（裸 `$` 就是它）；要取字段请写 $.路径"


def _hb(v):
    """`before` 的返回值守卫：必须是可迭代的行集合（也容忍外部函数返回 dict）。"""
    if v is UNDEF:
        raise TypeError("output.before: 返回了 undefined（没有值）—— " + _HOOK_HINT)
    if _ja(v) or _jo(v):
        return v
    raise TypeError(
        "output.before: 必须返回数组（行集合），得到 %s —— %s" % (_ty(v), _HOOK_HINT))


def _ha(v):
    """`after` 的返回值守卫：拦 undefined 哨兵（它会原样泄进输出，不是合法 JSON）。"""
    if v is UNDEF:
        raise TypeError("output.after: 返回了 undefined（没有值）—— " + _HOOK_HINT)
    return v


def _xp(rows, col, pos=None):
    """`output.expand` 将指定列的数组展开为多行，并保留其余字段。"""
    out = []
    ap = out.append
    for r in rows:
        if _jo(r):
            v = r.get(col)
            if _ja(v):
                for e in v:
                    c = dict(r)
                    c[col] = e
                    ap(c)
            else:
                ap(r)
        elif _ja(r):
            # 位置行只展开 `col` 对应单元格，其余字段按原位置复制。
            v = r[pos] if pos is not None and pos < len(r) else r
            if _ja(v):
                for e in v:
                    c = list(r)
                    if pos is not None and pos < len(c):
                        c[pos] = e
                    else:
                        c = [e]
                    ap(c)
            else:
                ap(r)
        else:
            ap(r)
    return out



# ---------------------------------------------------------------- 类型 / 存在
_TY_MAP = {int: "number", float: "number", str: "string", bool: "boolean",
           list: "array", tuple: "array", dict: "object", type(None): "null"}


def _ty(v):
    """`$type`：正常路径一次 `dict` 查表即返回；只有自定义子类才落 isinstance 链。"""
    if v is UNDEF:
        return UNDEF
    t = _TY_MAP.get(type(v))
    if t is not None:
        return t
    if _ja(v):
        return "array"
    if _jo(v):
        return "object"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "object"


def _ex(v):
    """Report whether a value is present rather than undefined."""
    return v is not UNDEF


def _b(v):
    """Return a value unchanged for generated boolean-field plumbing."""
    return v


def _df(v, d):
    """字段级 default：值为 undefined 时替换成编译期常量 d。"""
    return d if v is UNDEF else v


# ---------------------------------------------- JSONata 新增（A 类）
def _eu(v):
    """`$encodeUrl` 按 RFC 3986 保留字符与 `-._~`，其余字符使用百分号编码。"""
    if _ACC is not None and _HAS_EU and type(v) is str:
        # Rust 侧使用 ASCII 状态机，非字符串或未接管的值由下方 Python 路径处理。
        r = _ACC.eu(v)
        if r is not None:
            return r
    try:
        return urllib.parse.quote(v, safe="-._~!$&'()*+,;=:@/?#")
    except (AttributeError, TypeError):
        return UNDEF


#: `$decodeUrl` 不解码的字符（实测保留集）。
_URL_KEEP = frozenset("-._~/?#&=:@,;$+")
_HEX = frozenset("0123456789abcdefABCDEF")


def _du(v):
    """`$decodeUrl` 只解码非保留字符的转义，并保留保留字符的 `%XX` 形式。"""
    if type(v) is not str:
        return UNDEF
    if _ACC is not None and _HAS_DU:
        # 可选 Rust 后端使用纯 ASCII 状态机处理该转换。
        r = _ACC.du(v)
        if r is not None:
            return r
    out = []
    i, n = 0, len(v)
    while i < n:
        if v[i] != "%":
            out.append(v[i])
            i += 1
            continue
        if i + 2 >= n or v[i + 1] not in _HEX or v[i + 2] not in _HEX:
            return UNDEF
        b = int(v[i + 1:i + 3], 16)
        if b < 0x80:
            out.append(v[i:i + 3] if chr(b) in _URL_KEEP else chr(b))
            i += 3
            continue
        buf, j = bytearray(), i
        while j + 2 < n and v[j] == "%" and v[j + 1] in _HEX and v[j + 2] in _HEX:
            nb = int(v[j + 1:j + 3], 16)
            if nb < 0x80:
                break
            buf.append(nb)
            j += 3
        try:
            out.append(buf.decode("utf-8"))
        except UnicodeDecodeError:
            return UNDEF
        i = j
    return "".join(out)


def _zp(*arrays):
    """`$zip(...)` 截断至最短序列长度后逐列打包。"""
    if not arrays:
        return UNDEF
    cols = []
    for a in arrays:
        if _ja(a):
            cols.append(a)
        else:
            return UNDEF
    if (_ACC is not None and _HAS_ZP and len(cols) == _ZP_COLS
            and min(len(c) for c in cols) >= _ZP_MIN):
        r = _ACC.zp(*arrays)
        if r is not None:
            return r
    return [[c[i] for c in cols] for i in range(min(len(c) for c in cols))]


def _deep(v):
    """`$clone` 的递归体：容器深拷贝，标量原样返回。"""
    t = type(v)
    if t is dict or isinstance(v, MappingProxyType):
        return {k: _deep(x) for k, x in v.items()}
    if t is list or t is tuple or isinstance(v, FrozenList):
        return [_deep(x) for x in v]
    return v


def _cl(v):
    """`$clone(v)` 深拷贝对象或数组，并拒绝顶层标量。"""
    if _jo(v):
        if _ACC is not None and _HAS_CL and len(v) >= _CL_MIN_DICT:
            r = _ACC.cl(v)
            if r is not None:
                return r
        return _deep(v)
    if _ja(v):
        if (_ACC is not None and _HAS_CL and len(v) >= _CL_MIN_SEQ
                and not isinstance(v, FrozenList)):
            r = _ACC.cl(v)
            if r is not None:
                return r
        return _deep(v)
    return UNDEF


#: 正则字面量允许的标志位为 `i`、`m`、`s`、`x`，不支持 `g`。
_RX_FLAGS = {"i": re.I, "m": re.M, "s": re.S, "x": re.X}

#: `_rx` 对字符串 pattern/flags 缓存编译结果并在容量满时清空，键包含 flags 以避免不同选项串用。
_RX_CACHE = {}
_RX_CACHE_MAX = 128

#: `_RX_CACHE.get` 的缺省哨兵：必须与「缓存了 UNDEF」区分开。
_RX_MISS = object()


def _rx(pattern, flags=""):
    """编译正则字面量；无效 pattern 或 flags 返回 undefined。"""
    key = None
    if type(pattern) is str and type(flags) is str:
        key = (pattern, flags)
        hit = _RX_CACHE.get(key, _RX_MISS)
        if hit is not _RX_MISS:
            return hit
    bits = 0
    for ch in flags or "":
        bit = _RX_FLAGS.get(ch)
        if bit is None:
            if key is not None:
                if len(_RX_CACHE) >= _RX_CACHE_MAX:
                    _RX_CACHE.clear()
                _RX_CACHE[key] = UNDEF
            return UNDEF
        bits |= bit
    try:
        out = re.compile(pattern, bits)
    except (re.error, TypeError, ValueError):
        out = UNDEF
    if key is not None:
        if len(_RX_CACHE) >= _RX_CACHE_MAX:
            _RX_CACHE.clear()
        _RX_CACHE[key] = out
    return out


def _mt(v, rx, limit=UNDEF):
    """`$match(str, /re/[, limit])` 返回匹配记录列表，无命中时返回 undefined。"""
    if type(v) is not str or not hasattr(rx, "finditer"):
        return UNDEF
    cap = -1
    if limit is not UNDEF:
        if type(limit) is bool or not _num(limit):
            return UNDEF
        cap = int(limit)
        if cap <= 0:
            return UNDEF
    out = []
    try:
        for m in rx.finditer(v):
            out.append({"match": m.group(0), "index": m.start(),
                        "groups": list(m.groups())})
            if cap > 0 and len(out) >= cap:
                break
    except (TypeError, ValueError, re.error):
        return UNDEF
    return out or UNDEF


_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")
_DAY_NAMES = ("", ) + _WEEKDAYS
_MS_PIC = re.compile(r"\[([A-Za-z])([^\[\]]*)\]")
# 日期时间图样中 m/s 默认两位，其余数字分量默认一位。
_FMS_DEFAULT = {"Y": "1", "M": "1", "D": "1", "d": "1", "F": "n", "W": "1",
                "w": "1", "X": "1", "x": "1", "H": "1", "h": "1", "P": "n",
                "m": "01", "s": "01", "f": "1", "Z": "01:01", "z": "01:01",
                "C": "n", "E": "n"}
_FMS_INT = frozenset("YMDdFWwXxHhmsf")
_FMS_utc = timezone.utc
_FMS_EPOCH = datetime(1970, 1, 1, tzinfo=_FMS_utc)


def _fms_int_fmt(pic):
    """`analyseIntegerPicture` 的 Python 版：只认 letters/roman/words/十进制。"""
    fmt = {"primary": "decimal", "case": "lower", "ordinal": False,
           "mandatory": 0, "optional": 0, "seps": [], "regular": 0}
    semi = pic.rfind(";")
    if semi == -1:
        primary, mod = pic, None
    else:
        primary, mod = pic[:semi], pic[semi + 1:]
        if mod[:1] == "o":
            fmt["ordinal"] = True
    if primary == "A":
        fmt["case"] = "upper"
        fmt["primary"] = "letters"
        return fmt
    if primary == "a":
        fmt["primary"] = "letters"
        return fmt
    if primary == "I":
        fmt["case"] = "upper"
        fmt["primary"] = "roman"
        return fmt
    if primary == "i":
        fmt["primary"] = "roman"
        return fmt
    if primary == "W":
        fmt["case"] = "upper"
        fmt["primary"] = "words"
        return fmt
    if primary == "Ww":
        fmt["case"] = "title"
        fmt["primary"] = "words"
        return fmt
    if primary == "w":
        fmt["primary"] = "words"
        return fmt
    pos = 0
    for ch in reversed(primary):
        if ch == "#":
            pos += 1
            fmt["optional"] += 1
        elif "0" <= ch <= "9":
            pos += 1
            fmt["mandatory"] += 1
        else:
            fmt["seps"].append({"position": pos, "character": ch})
    if fmt["mandatory"]:
        seps = fmt["seps"]
        if not seps:
            fmt["regular"] = 0
        else:
            p0 = seps[0]["position"]
            same = all(x["position"] == p0 * (i + 1) for i, x in enumerate(seps))
            chars = set(x["character"] for x in seps)
            fmt["regular"] = p0 if (same and len(chars) == 1) else 0
    return fmt


def _fms_format_int(value, fmt):
    """`_formatInteger` 的 Python 版。"""
    negative = value < 0
    value = abs(value)
    prim = fmt["primary"]
    if prim == "letters":
        out = _alpha_num(value, fmt["case"] != "upper")
        if fmt["case"] == "upper":
            out = out.upper()
        return ("-" if negative else "") + out
    if prim == "roman":
        out = _roman_num(value)
        if fmt["case"] == "upper":
            out = out.upper()
        return ("-" if negative else "") + out
    if prim == "words":
        out = _en_words(value)
        if fmt["case"] == "upper":
            out = out.upper()
        elif fmt["case"] == "lower":
            out = out.lower()
        elif fmt["case"] == "title":
            out = out.title()
        return ("-" if negative else "") + out
    out = str(value)
    pad = fmt["mandatory"] - len(out)
    if pad > 0:
        out = "0" * pad + out
    if fmt["regular"]:
        step = fmt["regular"]
        n = (len(out) - 1) // step
        for i in range(n, 0, -1):
            p = len(out) - i * step
            out = out[:p] + fmt["seps"][0]["character"] + out[p:]
    else:
        for sep in reversed(fmt["seps"]):
            p = len(out) - sep["position"]
            out = out[:p] + sep["character"] + out[p:]
    return ("-" if negative else "") + out


#: `_fms_spec` 按 picture 缓存共享只读解析结果，容量达 128 时整体清空。
_FMS_CACHE = {}
_FMS_CACHE_MAX = 128

#: `_FMS_CACHE.get` 的缺省哨兵：必须与「缓存了 `None`（非法图样）」区分开。
_FMS_MISS = object()


def _fms_spec(picture):
    """`_fms_parse_picture` 的缓存外壳；返回值与后者逐位相同（含 `None`）。"""
    hit = _FMS_CACHE.get(picture, _FMS_MISS)
    if hit is not _FMS_MISS:
        return hit
    spec = _fms_parse_picture(picture)
    if len(_FMS_CACHE) >= _FMS_CACHE_MAX:
        _FMS_CACHE.clear()
    _FMS_CACHE[picture] = spec
    return spec


def _fms_parse_picture(picture):
    """解析日期时间图样并返回 literal 与 marker 片段序列。"""
    spec = []
    buf = []

    def flush():
        """Append the accumulated literal text to the parsed picture."""
        if buf:
            spec.append({"kind": "literal", "text": "".join(buf)})
            del buf[:]

    i, n = 0, len(picture)
    while i < n:
        ch = picture[i]
        if ch == "[":
            if i + 1 < n and picture[i + 1] == "[":
                buf.append("[")
                i += 2
                continue
            j = picture.find("]", i + 1)
            if j == -1:
                buf.append(picture[i:])
                break
            flush()
            spec.append({"kind": "marker", "text": picture[i + 1:j]})
            i = j + 1
        elif ch == "]" and i + 1 < n and picture[i + 1] == "]":
            buf.append("]")
            i += 2
        else:
            buf.append(ch)
            i += 1
    flush()
    for m in spec:
        if m["kind"] != "marker":
            continue
        raw = m["text"].replace(" ", "")
        comp = raw[:1]
        comma = raw.rfind(",")
        width = {}
        if comma != -1:
            wm = raw[comma + 1:]
            raw = raw[:comma]
            mn, _, mx = wm.partition("-")
            if mn not in ("", "*"):
                try:
                    width["min"] = int(mn)
                except ValueError:
                    return None
            if mx not in ("", "*"):
                try:
                    width["max"] = int(mx)
                except ValueError:
                    return None
        pres1 = raw[1:]
        pres2 = None
        if len(pres1) > 1 and pres1[-1] in "atco":
            pres2 = pres1[-1]
            pres1 = pres1[:-1]
        if not pres1:
            pres1 = _FMS_DEFAULT.get(comp)
            if pres1 is None:
                return None
        m["component"] = comp
        m["width"] = width
        m["pres2"] = pres2
        m["ordinal"] = pres2 == "o"
        names = None
        if pres1[0] == "n":
            names = "lower"
        elif pres1[0] == "N":
            names = "title" if len(pres1) > 1 and pres1[1] == "n" else "upper"
        m["names"] = names
        m["intfmt"] = None
        if names is None and comp in _FMS_INT:
            pat = pres1 + (";" + pres2 if pres2 else "")
            m["intfmt"] = _fms_int_fmt(pat)
            if "min" in width and m["intfmt"]["mandatory"] < width["min"]:
                m["intfmt"]["mandatory"] = width["min"]
            if comp == "Y":
                m["yn"] = -1
                if "max" in width:
                    m["yn"] = width["max"]
                    m["intfmt"]["mandatory"] = width["max"]
                else:
                    w = m["intfmt"]["mandatory"] + m["intfmt"]["optional"]
                    if w >= 2:
                        m["yn"] = w
        if comp in ("Z", "z"):
            m["intfmt"] = _fms_int_fmt(pres1)
        m["ordinal"] = bool(m.get("ordinal"))
    return spec


def _fms_frag(dt, comp):
    """根据日期时间分量代码提取对应值。"""
    d = dt.date()
    if comp == "Y":
        return dt.year
    if comp == "M":
        return dt.month
    if comp == "D":
        return dt.day
    if comp == "d":
        return (d - d.replace(month=1, day=1)).days + 1
    if comp == "F":
        return d.isoweekday()
    if comp in ("W", "X", "x", "w"):
        def start_first_week(year, month0):
            """Return the first full week boundary for a month scan."""
            # 越界年份（如 9999 年的下一年）没有有效周边界，返回 None 供调用点跳过比较并避免 datetime 越界异常。
            if not 1 <= year <= 9999:
                return None
            jan1 = datetime(year, month0 + 1, 1, tzinfo=_FMS_utc).date()
            dow = jan1.isoweekday()
            return jan1 + timedelta(days=8 - dow) if dow > 4 else jan1 - timedelta(days=dow - 1)

        def delta_weeks(a, b):
            """Return the day delta between two week-based calendar points."""
            return (b - a).days // 7 + 1

        if comp == "W":
            sw = start_first_week(d.year, 0)
            week = delta_weeks(sw, d)
            if week > 52:
                # 越界年份的周边界为 None，须先判空再比较日期。
                nxt = start_first_week(d.year + 1, 0)
                if nxt is not None and d >= nxt:
                    week = 1
            elif week < 1:
                week = delta_weeks(start_first_week(d.year - 1, 0), d)
            return week
        if comp == "w":
            sw = start_first_week(d.year, d.month - 1)
            week = delta_weeks(sw, d)
            if week > 4:
                ny, nm = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
                nxt = start_first_week(ny, nm - 1)
                if nxt is not None and d >= nxt:
                    week = 1
            elif week < 1:
                py, pm = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
                week = delta_weeks(start_first_week(py, pm - 1), d)
            return week
        if comp == "X":
            start = start_first_week(d.year, 0)
            end = start_first_week(d.year + 1, 0)
            if d < start:
                return d.year - 1
            if end is not None and d >= end:
                return d.year + 1
            return d.year
        start = start_first_week(d.year, d.month - 1)
        ny, nm = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        end = start_first_week(ny, nm - 1)
        if d < start:
            py, pm = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
            return pm
        if end is not None and d >= end:
            return nm
        return d.month
    if comp == "H":
        return dt.hour
    if comp == "h":
        return dt.hour % 12 or 12
    if comp == "P":
        return "pm" if dt.hour >= 12 else "am"
    if comp == "m":
        return dt.minute
    if comp == "s":
        return dt.second
    if comp == "f":
        return dt.microsecond // 1000
    return 0


def _fms_component(dt, m):
    """Render one parsed date-time picture component."""
    comp = m["component"]
    val = _fms_frag(dt, comp)
    if comp in _FMS_INT:
        if comp == "Y" and m.get("yn", -1) != -1:
            val = val % (10 ** m["yn"])
        if m["names"]:
            if comp in ("M", "x"):
                val = _MONTHS[val - 1]
            elif comp == "F":
                val = _DAY_NAMES[val]
            else:
                return UNDEF
            if m["names"] == "upper":
                val = val.upper()
            elif m["names"] == "lower":
                val = val.lower()
            w = m["width"]
            if w and "max" in w and len(val) > w["max"]:
                val = val[:w["max"]]
            return val
        return _fms_format_int(val, m["intfmt"])
    if comp == "f":
        return _fms_format_int(val, m["intfmt"])
    if comp in ("Z", "z"):
        fmt = m["intfmt"]
        offset = 0
        if fmt["regular"]:
            out = _fms_format_int(offset, fmt)
        else:
            nd = fmt["mandatory"]
            if nd in (1, 2):
                out = _fms_format_int(0, fmt)
            elif nd in (3, 4):
                out = _fms_format_int(offset, fmt)
            else:
                return UNDEF
        if offset >= 0:
            out = "+" + out
        if comp == "z":
            out = "GMT" + out
        if offset == 0 and m["pres2"] == "t":
            out = "Z"
        return out
    if comp in ("C", "E"):
        return "ISO"
    if comp == "P":
        return val.upper() if m["names"] == "upper" else val
    return None


def _fms(ms, picture=UNDEF):
    """`$fromMillis(ms[, picture])` 支持 ISO 8601 默认格式和图样分量语义。"""
    if type(ms) is bool or not _num(ms):
        return UNDEF
    if _ACC is not None and _HAS_FMS and (picture is UNDEF or picture is None):
        # Rust 加速仅覆盖默认 ISO 8601 形态，picture 输入继续走下方 Python 实现。
        r = _ACC.fms(ms)
        if r is not None:
            return r
    try:
        dt = _FMS_EPOCH + timedelta(milliseconds=float(ms))
    except (ValueError, OverflowError):
        return UNDEF
    if picture is UNDEF or picture is None:
        return (dt.strftime("%Y-%m-%dT%H:%M:%S.")
                + "%03d" % (dt.microsecond // 1000) + "Z")
    if type(picture) is not str:
        return UNDEF
    spec = _fms_spec(picture)
    if spec is None:
        return UNDEF
    out = []
    for m in spec:
        if m["kind"] == "literal":
            out.append(m["text"])
            continue
        piece = _fms_component(dt, m)
        if piece is UNDEF:
            return UNDEF
        if piece is None:
            out.append("[" + m["text"] + "]")
        else:
            out.append(piece)
    return "".join(out)


_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?$"
)


def _tms(v):
    """`$toMillis(str)` 将 ISO 8601 时间转换为毫秒并截断超过三位的小数秒。"""
    if type(v) is not str:
        return UNDEF
    if _ACC is not None and _HAS_TMS:
        # 可选 Rust 后端使用纯整数历法计算转换时间。
        r = _ACC.tms(v)
        if r is not None:
            return r
    m = _ISO_RE.match(v.strip())
    if m is None:
        return UNDEF
    y, mo, d, hh, mi, ss, frac, tz = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0),
                      int(ss or 0), tzinfo=timezone.utc)
        base = int(dt.timestamp()) * 1000
    except (ValueError, OSError, OverflowError):
        return UNDEF
    if tz is not None and tz != "Z":
        body = tz[1:].replace(":", "")
        off = int(body[:2]) * 60 + int(body[2:])
        base -= (off if tz[0] == "+" else -off) * 60000
    return base + int((frac or "0")[:3].ljust(3, "0"))


_ONES_EN = ("zero", "one", "two", "three", "four", "five", "six", "seven",
            "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen",
            "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS_EN = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
            "eighty", "ninety")
_SCALES_EN = ("", "thousand", "million", "billion", "trillion")


def _en2(n):
    """Spell a number from zero through ninety-nine in English."""
    if n < 20:
        return _ONES_EN[n]
    t, r = divmod(n, 10)
    return _TENS_EN[t] + ("-" + _ONES_EN[r] if r else "")


def _en3(n):
    """Spell a non-negative number below one thousand."""
    h, r = divmod(n, 100)
    out = []
    if h:
        out.append(_ONES_EN[h] + " hundred")
    if r:
        if h:
            out.append("and")
        out.append(_en2(r))
    return " ".join(out)


def _en_words(n):
    """Spell an integer using English scale words and recursive grouping."""
    if n == 0:
        return "zero"
    neg, n, groups = n < 0, abs(n), []
    # 超出 trillion 量级时将高位并入最大量级递归处理，避免索引越界。
    top = len(_SCALES_EN) - 1
    unit = 1000 ** top
    if n >= unit * 1000:
        head, rest = divmod(n, unit)
        txt = _en_words(head) + " " + _SCALES_EN[top]
        if rest:
            txt += ", " + _en_words(rest)
        return ("-" if neg else "") + txt
    while n:
        n, r = divmod(n, 1000)
        groups.append(r)
    parts = []
    for i in range(len(groups) - 1, -1, -1):
        if not groups[i]:
            continue
        seg = _en3(groups[i])
        if i:
            seg += " " + _SCALES_EN[i]
        parts.append(seg)
    return ("-" if neg else "") + ", ".join(parts)


_EN_WORDS = {w: i for i, w in enumerate(_ONES_EN)}
_EN_WORDS.update({w: 10 * i for i, w in enumerate(_TENS_EN) if w})
_EN_WORDS.update({"hundred": 100, "thousand": 1000, "million": 1000000,
                  "billion": 1000000000, "trillion": 1000000000000})


def _en_parse(s):
    """Parse English number words into an integer or undefined."""
    total, cur = 0, 0
    for tok in s.lower().replace(",", " ").replace("-", " ").split():
        if tok == "and":
            continue
        val = _EN_WORDS.get(tok)
        if val is None:
            return UNDEF
        if val >= 100:
            total += (cur or 1) * val
            cur = 0
        else:
            cur += val
    return total + cur


def _alpha_num(n, lower):
    """Convert a positive integer to spreadsheet-style alphabetic digits."""
    if n <= 0:
        return ""
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out.lower() if lower else out


_ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
          (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"),
          (4, "IV"), (1, "I"))


#: 罗马数字输出最多允许 2²⁰ 个字符，避免超大数值产生过长字符串。
_ROMAN_MAX = 1 << 20


def _roman_len(n):
    """罗马数字表示的长度（不分配字符串，只算位数）。"""
    if n <= 0:
        return 0
    total = 0
    for val, sym in _ROMAN:
        k = n // val
        if k:
            total += k * len(sym)
            n -= k * val
    return total


def _roman_num(n):
    """将整数转换为罗马数字。"""
    if n <= 0:
        return ""
    out = []
    for val, sym in _ROMAN:
        k = n // val
        if k:
            out.append(sym * k)
            n -= k * val
    return "".join(out)


def _roman_parse(s):
    """Parse additive and subtractive Roman numeral pairs."""
    up = s.upper()
    vals = dict((sym, val) for val, sym in _ROMAN)
    total, i = 0, 0
    while i < len(up):
        two = up[i:i + 2]
        if len(two) == 2 and two in vals:
            total += vals[two]
            i += 2
            continue
        one = up[i]
        if one not in vals:
            return UNDEF
        total += vals[one]
        i += 1
    return total


def _fgi(v, picture):
    """`$formatInteger(value, picture)` 支持十进制、字母、罗马数字和英文单词子集。"""
    if type(v) is bool or not _num(v) or type(picture) is not str or not picture:
        return UNDEF
    # 仅十进制掩码图样进入 Rust 门控，字母和英文单词图样继续由 Python 处理。
    if _ACC is not None and _HAS_FGI and picture not in _FGI_ALPHA and "." not in picture:
        r = _ACC.fgi(v, picture)
        if r is not None:
            return r
    n = int(v)
    if picture == "A":
        return _alpha_num(n, False)
    if picture == "a":
        return _alpha_num(n, True)
    if picture in ("I", "i"):
        # 罗马图样的输出长度与值成正比：超过 `_ROMAN_MAX` 直接 undefined。
        if _roman_len(n) > _ROMAN_MAX:
            return UNDEF
        out = _roman_num(n)
        return out if picture == "I" else out.lower()
    if picture in ("w", "W", "Ww"):
        txt = _en_words(n)
        return txt.upper() if picture == "W" else (txt.title() if picture == "Ww" else txt)
    # 十进制图样必须含以 0 结尾的整数子图，否则返回 undefined。
    if not picture or picture[0] == "," or picture[-1] == ",":
        return UNDEF
    if "." in picture:
        return UNDEF
    last = picture.rsplit(",", 1)[-1]
    if "0" not in last or set(last) - set("0#"):
        return UNDEF
    width = sum(1 for ch in last if ch in "0#")
    mand = last.count("0")
    digits = str(abs(n)).zfill(mand)
    if "," in picture:
        parts, s = [], digits
        while len(s) > width:
            parts.insert(0, s[-width:])
            s = s[:-width]
        if s:
            parts.insert(0, s)
        digits = ",".join(parts)
    return ("-" if n < 0 else "") + digits


def _pgi(v, picture):
    """`$parseInteger(str, picture)`：十进制/字母/罗马/单词（子集）。"""
    if type(v) is not str or type(picture) is not str or not picture:
        return UNDEF
    if _ACC is not None and _HAS_PGI:
        # Rust 对合法十进制图样有收益；异常、字母或超大数输入的额外门控成本不划算，因此保留无条件尝试并允许回退。
        r = _ACC.pgi(v, picture)
        if r is not None:
            return r
    s = v.strip()
    if picture in ("A", "a"):
        if not s.isalpha():
            return UNDEF
        n = 0
        for ch in s.upper():
            n = n * 26 + (ord(ch) - 64)
        return n
    if picture in ("I", "i"):
        return _roman_parse(s)
    if picture in ("w", "W", "Ww"):
        return _en_parse(s)
    if not picture or picture[0] == "," or picture[-1] == "," or "." in picture:
        return UNDEF
    last = picture.rsplit(",", 1)[-1]
    if "0" not in last or set(last) - set("0#"):
        return UNDEF
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return UNDEF
    return -int(digits) if neg else int(digits)


HELPERS = {
    "_ad": _ad, "_sb": _sb, "_ml": _ml, "_dv": _dv, "_md": _md, "_pg": _pg,
    "_cc": _cc, "_and": _and, "_or": _or, "_nt": _nt, "_neg": _neg, "_pos": _pos,
    "_eq": _eq, "_ne": _ne, "_lt": _lt, "_le": _le, "_gt": _gt, "_ge": _ge,
    "_in": _in, "_S": _S, "_up": _up, "_lo": _lo, "_tm": _tm, "_ln": _ln,
    "_ct": _ct, "_sp": _sp, "_jn": _jn, "_ss": _ss, "_ix": _ix, "_cn": _cn,
    "_N": _N, "_B": _B, "_ab": _ab, "_fl": _fl, "_ce": _ce, "_ro": _ro,
    "_sq": _sq, "_pw": _pw, "_ar": _ar, "_ob": _ob, "_ix_get": _ix_get,
    "_ty": _ty, "_ex": _ex, "_b": _b, "_num": _num, "_tru": _tru,
    "_co": _co, "_df": _df, "_rl": _rl, "is_u": is_u,
    # 字符串补充（A 类）
    "_pd": _pd, "_sbb": _sbb, "_sba": _sba, "_rp": _rp, "_b64e": _b64e,
    "_b64d": _b64d, "_ue": _ue, "_ud": _ud, "_fb": _fb, "_fnm": _fnm,
    # 数值 / 数组（A 类）
    "_sm": _sm, "_mn": _mn, "_mx": _mx, "_av": _av, "_ap": _ap,
    "_as_list": _as_list, "_rv": _rv,
    "_so": _so, "_ds": _ds, "_mg": _mg, "_ky": _ky, "_vl": _vl, "_lk": _lk,
    "_sr": _sr, "_sg": _sg,
    # 高阶函数（B 类）
    "_mp": _mp, "_fi": _fi, "_rd": _rd, "_ea": _ea, "_sf": _sf, "_gb": _gb,
    # 非确定函数（C 类）与输入归一化
    "_nw": _nw, "_ms": _ms, "_rn": _rn, "_sh": _sh, "_RW": _RW,
    # 数据级钩子守卫
    "_hb": _hb, "_ha": _ha, "_xp": _xp,
    # JSONata 新增（A 类）
    "_eu": _eu, "_du": _du, "_zp": _zp, "_cl": _cl, "_rx": _rx,
    "_mt": _mt, "_fms": _fms, "_tms": _tms, "_fgi": _fgi, "_pgi": _pgi,
}

UNDEFINED_SEMANTICS = (
    "& 不传播 undefined（当空串）",
    "or/and 的 undefined 参与运算",
    "= / != 遇 undefined 返回 False",
    "大小比较遇 undefined 返回 undefined",
    "数组字面量跳过 undefined",
    "对象字面量丢弃 undefined 键",
)


# ------------------------------------------------------ 助手源码文本（派生）
def _helper_source(name, fn):
    """`HELPERS[name]` -> 源码文本；取不到就报错，绝不静默留空。"""
    try:
        text = inspect.getsource(fn)
    except (OSError, TypeError) as exc:  # pragma: no cover - 打包/REPL 无源码时
        raise RuntimeError(f"无法取得 helper {name} 的源码: {exc}") from exc
    return text if text.endswith("\n") else text + "\n"


SOURCE = {name: _helper_source(name, fn) for name, fn in HELPERS.items()}


# 产物里需要 `import math` 的助手。产物发的是**裸** `import math`。
SOURCE_NEEDS_MATH = frozenset(
    n for n, t in SOURCE.items() if "math" in t or "_M." in t) - {"_pw"}

#: 产物头部的前导常量。
SOURCE_PRELUDE = ""

#: 产物里的短名哨兵（P0-1）：与 `UNDEF` **同一个**单例对象，绝不是字面量。
_U = UNDEF

#: `from dcg.runtime import*` 的导出面（产物就靠这一行拿到全部 helper）。
__all__ = sorted(
    set(SOURCE) | set(HELPERS) | {"_cmp_ok"} |
    {"UNDEF", "_U", "is_u", "HELPERS", "SOURCE", "SOURCE_NEEDS_MATH",
     "SOURCE_PRELUDE", "UNDEFINED_SEMANTICS", "CLOCK", "RANDOM"}
)
