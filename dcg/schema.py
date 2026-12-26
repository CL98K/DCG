"""Validate and normalize DCG schemas."""

import json
import re

#: Module names must be valid Python identifiers.
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: Field names must be valid identifiers and avoid generated local names.
FNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

TYPES = ("int64", "int32", "float64", "str", "bool", "list", "object", "any")
SHAPES = ("list", "dict", "index", "rows")

VALUE_KEYS = ("value", "const", "expr")
FIELD_KEYS = frozenset({
    "type", "optional", "default", "value", "const", "expr", "fields",
    # `itype` optionally declares the element type of a list field.
    "itype",
    # `aggregate=True` marks an object field as a column container for dict output.
    "aggregate",
})
TOP_KEYS = frozenset({"name", "input", "output", "out"})
OUTPUT_KEYS = frozenset({"shape", "before", "after", "trace", "where",
                         "expand"})

#: Prefixes distinguish output expressions from qualified function hooks.
HOOK_EXPR = "="
HOOK_FUNC = "@"

#: These patterns recognize named, bracketed, and numeric path segments.
_SEG_NAMED = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(.*)$")
_SEG_BRACKET = re.compile(r"^\[(.*?)\](.*)$")
_SEG_NUM = re.compile(r"^(\d+)(.*)$")

#: External function names require multiple dot-separated identifiers.
_QUALNAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$")


class SchemaError(ValueError):
    """带 JSON 路径的 schema 错误。"""

    def __init__(self, path, msg):
        """保存错误路径和消息，并初始化异常文本。"""
        self.path = path
        self.msg = msg
        super().__init__(f"{path}: {msg}")


def _err(path, msg):
    """以带路径信息的 SchemaError 终止校验。"""
    raise SchemaError(path, msg)


def _kid(path, key):
    """将子键名拼接到现有 JSON 路径。"""
    return f"{path}.{key}" if path else key


def _idx(path, i):
    """将数组下标附加到 JSON 路径。"""
    return f"{path}[{i}]"


def parse_value_path(src, path=""):
    """将 ``$`` 路径解析为字符串键与整数下标组成的元组。"""
    if isinstance(src, (tuple, list)):
        segs_out = []
        for seg in src:
            if isinstance(seg, bool) or not isinstance(seg, (str, int)):
                _err(path, f"value 路径下标非法: {seg!r}")
            segs_out.append(seg)
        return tuple(segs_out)
    if not isinstance(src, str):
        _err(path, f"value 必须是字符串（或已规范化的链），得到 {type(src).__name__}")
    s = src.strip()
    if not s.startswith("$"):
        _err(path, f'value 必须是 "$" 开头的路径（如 "$.a.b"），得到 {src!r}；'
                   f'v2 里裸字符串不是路径')
    s = s[1:]
    segs = []
    while s:
        if s[0] == ".":                 # 冗余/分隔点号
            s = s[1:]
            continue
        if s[0] == "[":                 # 方括号段
            m = _SEG_BRACKET.match(s)
            if not m:
                _err(path, f"value 路径非法: {src!r}（方括号未闭合: {s!r}）")
            body, s = m.group(1), m.group(2)
            body = body.strip()
            if len(body) >= 2 and body[0] == body[-1] and body[0] in "'\"":
                segs.append(body[1:-1])            # 引号段：字符串键
            elif re.fullmatch(r"\d+", body):
                segs.append(int(body))             # 纯数字：整数下标
            else:
                _err(path, f"value 路径下标非法: [{body}]")
            continue
        m = _SEG_NUM.match(s)
        if m:                           # 纯数字段 = 整数下标
            segs.append(int(m.group(1)))
            s = m.group(2)
            continue
        m = _SEG_NAMED.match(s)
        if m:
            segs.append(m.group(1))
            s = m.group(2)
            continue
        _err(path, f"value 路径非法: {src!r}（剩余 {s!r}）")
    return tuple(segs)


def _check_type(spec, path):
    """检查字段类型声明并返回合法类型名。"""
    if "type" not in spec:
        _err(path, '缺少必填键 "type"')
    t = spec["type"]
    if t not in TYPES:
        # Keep type errors consistent with the other validation messages.
        _err(_kid(path, "type"),
             f"必须是 {'/'.join(TYPES)} 之一，得到 {t!r}")
    return t


def _check_default(v, t, path):
    """default 必须是 JSON 常量且与声明 type 相容（None 表示 JSON null）。"""
    if t != "any":
        if t in ("int64", "int32"):
            ok = isinstance(v, int) and not isinstance(v, bool)
        elif t == "float64":
            ok = isinstance(v, (int, float)) and not isinstance(v, bool)
        elif t == "str":
            ok = isinstance(v, str)
        elif t == "bool":
            ok = isinstance(v, bool)
        elif t == "list":
            ok = isinstance(v, list)
        else:  # object
            ok = isinstance(v, dict)
        if not ok:
            _err(_kid(path, "default"),
                 f"default 与 type={t!r} 不匹配: {v!r}")
    try:
        json.dumps(v, allow_nan=False)
    except (TypeError, ValueError) as exc:
        _err(_kid(path, "default"), f"default 必须是 JSON 值: {exc}")


def _norm_field(name, spec, path):
    """校验单个字段定义并生成规范化规格。"""
    if not isinstance(spec, dict):
        _err(path, f"字段定义必须是 object，得到 {type(spec).__name__}")
    unknown = set(spec) - FIELD_KEYS
    if unknown:
        _err(path, "未知键: " + ", ".join(sorted(unknown)))
    t = _check_type(spec, path)
    optional = spec.get("optional", False)
    if not isinstance(optional, bool):
        _err(_kid(path, "optional"), "optional 必须是 bool")

    has_nested = "fields" in spec

    itype = spec.get("itype")
    if itype is not None:
        if not isinstance(itype, str) or itype not in TYPES:
            _err(_kid(path, "itype"),
                 f"必须是 {'/'.join(TYPES)} 之一，得到 {itype!r}")
        if t != "list":
            _err(_kid(path, "itype"),
                 'itype 只能用在 type 为 "list" 的字段上')
        if has_nested:
            _err(_kid(path, "itype"),
                 '"itype" 与 "fields" 互斥：带 fields 的 list 元素由 fields 描述')

    given = [k for k in VALUE_KEYS if k in spec]
    has_default = "default" in spec
    if has_default:
        if has_nested:
            _err(_kid(path, "default"),
                 "结构字段（fields）不能设 default：其值不会是 undefined")
        _check_default(spec["default"], t, path)
    if has_nested and t not in ("object", "list"):
        _err(_kid(path, "fields"), '只有 type 为 "object" 或 "list" 才能用 "fields"')
    if has_nested and given:
        _err(path, '"fields" 与 value/const/expr 互斥')
    aggregate = spec.get("aggregate", False)
    if not isinstance(aggregate, bool):
        _err(_kid(path, "aggregate"), "aggregate 必须是 bool")
    if aggregate and not has_nested:
        _err(_kid(path, "aggregate"),
             'aggregate 只能用在带 "fields" 的 object 字段上')
    if aggregate and t != "object":
        _err(_kid(path, "aggregate"),
             'aggregate 只能用在 type 为 "object" 的字段上')
    if has_nested:
        if not spec["fields"]:
            _err(_kid(path, "fields"), "fields 不能为空 object")
        fields = {}
        for fname, fspec in spec["fields"].items():
            _check_fname(fname, _kid(path, "fields"))
            fields[fname] = _norm_field(
                fname, fspec, _kid(_kid(path, "fields"), fname))
        out = {"type": t, "optional": optional, "fields": fields}
        if aggregate:
            out["aggregate"] = True
        return out
    if len(given) != 1:
        if not given:
            _err(path, 'value/const/expr 必须恰好提供一个（一个都没给）')
        _err(path, f'value/const/expr 必须恰好提供一个（给了 {len(given)} 个: '
                  f'{"、".join(given)}）')
    which = given[0]
    out = {"type": t, "optional": optional}
    if which == "value":
        out["value"] = parse_value_path(spec["value"], _kid(path, "value"))
    elif which == "const":
        out["const"] = spec["const"]
    else:
        raw = spec["expr"]
        if not isinstance(raw, str):
            _err(_kid(path, "expr"), "expr 必须是字符串")
        out["expr"] = raw
    if has_default:
        out["default"] = spec["default"]
    if itype is not None:
        out["itype"] = itype
    return out


def _check_fname(fname, path):
    """检查字段名的标识符格式及生成代码保留名冲突。"""
    if not isinstance(fname, str) or not FNAME_RE.match(fname):
        _err(path, f"字段名必须是合法标识符，得到 {fname!r}")
    if fname in ("rows", "row", "r", "out", "ap", "_"):
        _err(path, f"字段名 {fname!r} 与生成码内建名冲突，请改名")


def _norm_hook(out_cfg, key):
    """将整体数据钩子规范化为表达式或限定函数名。"""
    raw = out_cfg.get(key, None)
    if raw is None:
        return None
    if isinstance(raw, bool):
        _err(_kid("output", key),
             f"{key} 不接受布尔值：它是「整体数据 → 新数据」的转换钩子，"
             f'请写 JSONata 表达式（如 "= $map($, function($r){{ $r }})"）'
             f'或外部函数（"@pkg.mod.fn"）')
    if not isinstance(raw, str):
        _err(_kid("output", key),
             f'必须是表达式字符串或 "@pkg.mod.fn"，得到 {type(raw).__name__}')
    text = raw.strip()
    if not text:
        _err(_kid("output", key), "不能是空字符串")
    if text.startswith(HOOK_FUNC):
        qual = text[len(HOOK_FUNC):].strip()
        if not _QUALNAME_RE.match(qual):
            _err(_kid("output", key),
                 f'外部函数必须是 "@pkg.mod.fn" 形式，得到 {raw!r}')
        return ("func", qual)
    if text.startswith(HOOK_EXPR):
        text = text[len(HOOK_EXPR):].strip()
        if not text:
            _err(_kid("output", key), f'"=" 之后缺少表达式，得到 {raw!r}')
    return ("expr", text)


def _normalized_value_path(spec, path):
    """返回字段里已是规范化段 tuple 的 `value` 的路径；没有则 None。"""
    if not isinstance(spec, dict):
        return None
    if isinstance(spec.get("value"), tuple):
        return _kid(path, "value")
    subs = spec.get("fields")
    if isinstance(subs, dict):
        for name, sub in subs.items():
            hit = _normalized_value_path(sub, _kid(_kid(path, "fields"), name))
            if hit is not None:
                return hit
    return None


def _reject_normalized(schema):
    """拒绝把内部规范化结果再次当作原始输入。"""
    if not isinstance(schema, dict):
        return
    _hint = ("收到 dcg.validate() 返回的规范化内部形态（{shape}），不是可信输入："
             "请把**原始 schema** 直接传给 generate()/build()（它们会自行校验），"
             "不要先 validate() 再把结果回喂")
    out = schema.get("out")
    if isinstance(out, dict):
        fields = out.get("fields")
        if isinstance(fields, dict):
            for name, spec in fields.items():
                hit = _normalized_value_path(spec, _kid("out.fields", name))
                if hit is not None:
                    _err(hit, _hint.format(shape="value 段 tuple"))
    out_cfg = schema.get("output")
    if isinstance(out_cfg, dict):
        for key in ("before", "after"):
            if isinstance(out_cfg.get(key), tuple):
                _err(_kid("output", key), _hint.format(shape="钩子二元组"))
    inp = schema.get("input")
    if isinstance(inp, dict) and isinstance(inp.get("source"), tuple):
        _err("input.source", _hint.format(shape="段 tuple"))


def validate(schema):
    """校验输入并返回规范化 schema；错误携带 JSON 路径。"""
    if not isinstance(schema, dict):
        _err("", f"schema 必须是 object，得到 {type(schema).__name__}")
    _reject_normalized(schema)
    unknown = set(schema) - TOP_KEYS
    if unknown:
        _err("", "未知顶层键: " + ", ".join(sorted(unknown)))

    name = schema.get("name")
    if not isinstance(name, str):
        _err("name", "缺少必填键或类型错误")
    if not NAME_RE.match(name):
        _err("name", f"必须是 [A-Za-z_][A-Za-z0-9_]*，得到 {name!r}")

    inp = schema.get("input", {})
    if not isinstance(inp, dict):
        _err("input", "必须是 object")
    uin = set(inp) - {"source"}
    if uin:
        _err("input", "未知键: " + ", ".join(sorted(uin)))
    raw_src = inp.get("source", None)
    if raw_src is None:
        inp = {"source": ()}
    else:
        # Parse the row-collection path with the field-value path grammar.
        inp = {"source": parse_value_path(raw_src, "input.source")}

    out_cfg = schema.get("output", None)
    if out_cfg is None:
        _err("output", "缺少必填键")
    if not isinstance(out_cfg, dict):
        _err("output", "必须是 object")
    for legacy, repl in (("filter", "before"), ("post", "after")):
        if legacy in out_cfg:
            _err(_kid("output", legacy),
                 f'"{legacy}" 不存在：逐行钩子已被「整体数据 → 新数据」的'
                 f'"{repl}" 取代（"= <表达式>" 或 "@pkg.mod.fn"）')
    uo = set(out_cfg) - OUTPUT_KEYS
    if uo:
        _err("output", "未知键: " + ", ".join(sorted(uo)))
    shape = out_cfg.get("shape", "list")
    if shape not in SHAPES:
        _err("output.shape", f"必须是 {SHAPES} 之一，得到 {shape!r}")
    trace = out_cfg.get("trace", False)
    if not isinstance(trace, bool):
        _err(_kid("output", "trace"), "必须是 bool")
    # Normalize before and after as whole-data hooks.
    before = _norm_hook(out_cfg, "before")
    after = _norm_hook(out_cfg, "after")

    out = schema.get("out")
    if out is None:
        _err("out", "缺少必填键")
    if not isinstance(out, dict):
        _err("out", f"必须是 object，得到 {type(out).__name__}")
    out_fields = out.get("fields")
    if out_fields is None:
        if "type" in out and out.get("type") != "object":
            _err("out.type", 'out 必须是 type="object"')
        _err("out.fields", "缺少必填键")
    if not isinstance(out_fields, dict):
        _err("out.fields", f"必须是 object，得到 {type(out_fields).__name__}")
    if not out_fields:
        _err("out.fields", "至少需要一个字段")
    fields = {}
    for fname, fspec in out_fields.items():
        _check_fname(fname, "out.fields")
        fields[fname] = _norm_field(fname, fspec, _kid("out.fields", fname))

    # Apply where as a per-row predicate in the input-row scope.
    where = out_cfg.get("where")
    if where is not None:
        if not isinstance(where, str) or not where.strip():
            _err("output.where", "必须是表达式字符串")
        where = where.strip()
    # Expand one output array field into multiple rows for row-shaped outputs.
    expand = out_cfg.get("expand")
    if expand is not None:
        if not isinstance(expand, str) or not expand.strip():
            _err("output.expand", "必须是 out.fields 里声明的字段名")
        expand = expand.strip()
        if expand not in fields:
            _err("output.expand",
                 f"必须是 out.fields 里声明的字段名，得到 {expand!r}")
        if shape not in ("list", "rows"):
            _err("output.expand",
                 f'只在 output.shape 为 "list" 或 "rows" 时生效，'
                 f'当前是 "{shape}"；要展开请改用行式形状')

    return {
        "name": name,
        "input": inp,
        "output": {
            "shape": shape,
            "before": before,
            "after": after,
            "trace": trace,
            "where": where,
            "expand": expand,
        },
        "out": {"type": "object", "fields": fields},
    }


# ---------------------------------------------------------------------------
def value_source(spec):
    """按优先级返回字段来源种类及其载荷。"""
    if "fields" in spec:
        return ("fields", spec["fields"])
    if "value" in spec:
        return ("value", spec["value"])
    if "const" in spec:
        return ("const", spec["const"])
    return ("expr", spec["expr"])


def is_optional(spec):
    """将字段规格的 optional 标记转换为布尔值。"""
    return bool(spec.get("optional"))


__all__ = ["SchemaError", "validate", "parse_value_path", "value_source",
           "is_optional", "TYPES", "SHAPES",
    "NAME_RE", "FNAME_RE"]
