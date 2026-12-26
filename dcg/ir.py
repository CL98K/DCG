"""DCG 的不可变中间表示节点与遍历工具。"""

LIT = "lit"
FIELD = "field"
INDEX = "index"
ROOT = "root"
VAR = "var"
UNARY = "unary"
BIN = "bin"
COND = "cond"
CALL = "call"
RFUNC = "rfunc"
ARRAY = "array"
OBJECT = "object"
PY = "py"
PYBLOCK = "pyblock"
RANGE = "range"
LAMBDA = "lambda"

KINDS = frozenset({LIT, FIELD, INDEX, ROOT, VAR, UNARY, BIN, COND, CALL,
                   RFUNC, ARRAY, OBJECT, PY, PYBLOCK, RANGE, LAMBDA})

UNARY_OPS = frozenset({"-", "+", "not"})

#: `bin.op` -> (含义, undefined 语义族)。
BIN_OPS = {
    "+": ("算术", "propagate"), "-": ("算术", "propagate"),
    "*": ("算术", "propagate"), "/": ("算术", "propagate"),
    "%": ("算术", "propagate"),
    "&": ("字符串拼接", "empty"),
    "=": ("相等", "false"), "!=": ("相等", "false"),
    "<": ("大小", "undef"), "<=": ("大小", "undef"),
    ">": ("大小", "undef"), ">=": ("大小", "undef"),
    "and": ("逻辑", "jsonata"), "or": ("逻辑", "jsonata"),
    "in": ("成员", "false"),
    "?:": ("空值合并(布尔)", "jsonata"), "??": ("空值合并(undefined)", "jsonata"),
}


def lit(value, loc=None):
    """创建携带原值与源码位置的字面量节点。"""
    return (LIT, value, loc)


def field(name, loc=None):
    """创建按名称读取字段的节点。"""
    return (FIELD, name, loc)


def index(base, idx, loc=None):
    """创建从基础表达式读取下标的节点。"""
    return (INDEX, base, idx, loc)


def root(loc=None):
    """创建引用当前根数据的节点。"""
    return (ROOT, loc)


def var(name, loc=None):
    """创建引用局部变量的节点。"""
    return (VAR, name, loc)


def unary(op, operand, loc=None):
    """校验一元运算符并组装操作数节点。"""
    if op not in UNARY_OPS:
        raise ValueError(f"未知一元运算符: {op!r}")
    return (UNARY, op, operand, loc)


def bin_(op, left, right, loc=None):
    """校验二元运算符并组装左右操作数节点。"""
    if op not in BIN_OPS:
        raise ValueError(f"未知二元运算符: {op!r}")
    return (BIN, op, left, right, loc)


def cond(test, then, orelse, loc=None):
    """创建包含条件及两个分支的节点。"""
    return (COND, test, then, orelse, loc)


def call(fname, args, loc=None):
    """创建函数调用节点并复制参数序列。"""
    return (CALL, fname, list(args), loc)


def rfunc(qualname, args, loc=None):
    """创建限定名函数调用节点并复制参数序列。"""
    return (RFUNC, qualname, list(args), loc)


def array(items, loc=None):
    """创建数组节点并保存元素序列副本。"""
    return (ARRAY, list(items), loc)


def obj(pairs, loc=None):
    """创建对象节点并保存键值对序列副本。"""
    return (OBJECT, list(pairs), loc)


def py(source, free_field_names=(), loc=None):
    """创建内嵌 Python 表达式节点及自由字段清单。"""
    return (PY, source, list(free_field_names), loc)


def pyblock(stmts_source, free_field_names=(), loc=None):
    """创建多语句 Python 块节点。"""
    return (PYBLOCK, stmts_source, list(free_field_names), loc)


def rng(lo, hi, loc=None):
    """创建保存下界与上界表达式的范围节点。"""
    return (RANGE, lo, hi, loc)


def lam(params, body, loc=None):
    """创建参数列表与函数体组成的 lambda 节点。"""
    return (LAMBDA, list(params), body, loc)


def kind(node):
    """返回节点元组中的种类标记。"""
    return node[0]


def loc_of(node):
    """从节点末项识别并返回源码位置。"""
    if not isinstance(node, tuple) or not node:
        return None
    last = node[-1]
    return last if isinstance(last, tuple) and len(last) == 2 else None


def children(node):
    """按节点类型提取直接子节点。"""
    k = node[0]
    if k == INDEX:
        return (node[1], node[2])
    if k == UNARY:
        return (node[2],)
    if k == BIN:
        return (node[2], node[3])
    if k == COND:
        return (node[1], node[2], node[3])
    if k in (CALL, RFUNC):
        return tuple(node[2])
    if k == ARRAY:
        return tuple(node[1])
    if k == OBJECT:
        return tuple(v for _, v in node[1])
    if k == RANGE:
        return (node[1], node[2])
    if k == LAMBDA:
        return (node[2],)
    return ()


def walk(node):
    """以深度优先顺序产出节点及其后代。"""
    if not isinstance(node, tuple):
        return
    yield node
    for c in children(node):
        yield from walk(c)


def is_const(node):
    """判断节点是否只由字面量和常量运算组成。"""
    k = node[0]
    if k == LIT:
        return True
    if k == ARRAY:
        return all(is_const(i) for i in node[1])
    if k == OBJECT:
        return all(is_const(v) for _, v in node[1])
    if k == UNARY:
        return is_const(node[2])
    if k == BIN:
        return is_const(node[2]) and is_const(node[3])
    return False


def key_path(node):
    """将字段及字面量下标链折叠为路径；不匹配时返回 ``None``。"""
    k = node[0]
    if k == FIELD:
        return (node[1],)
    if k == INDEX:
        base = key_path(node[1])
        idx = node[2]
        if base is None or idx[0] != LIT or not isinstance(idx[1], (int, str)):
            return None
        return base + (idx[1],)
    return None


__all__ = [
    "LIT", "FIELD", "INDEX", "ROOT", "VAR", "UNARY", "BIN", "COND", "CALL",
    "RFUNC", "ARRAY", "OBJECT", "PY", "PYBLOCK", "RANGE", "LAMBDA", "KINDS",
    "UNARY_OPS", "BIN_OPS",
    "lit", "field", "index", "root", "var", "unary", "bin_", "cond", "call",
    "rfunc", "array", "obj", "py", "pyblock", "rng", "lam",
    "kind", "loc_of", "children", "walk", "is_const", "key_path",
]
