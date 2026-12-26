# -*- coding: utf-8 -*-
"""Parse JSONata tokens into an internal AST using Pratt precedence parsing."""
from __future__ import annotations

import ast as pyast

from .lexer import JxSyntaxError, lex_tokens
from .policy import STRUCTURAL, Unsupported

__all__ = ["BP", "Parser", "parse", "parse_expr"]

#: Binding powers determine infix precedence.
BP = {
    "or": 10,
    "and": 20,
    "=": 30, "!=": 30, "<": 30, "<=": 30, ">": 30, ">=": 30, "in": 30,
    "&": 40,
    "+": 50, "-": 50,
    "*": 60, "/": 60, "%": 60,
}

POSTFIX_BP = 90          # . [ (
RANGE_BP = 45            # ..
UNARY_BP = 70            # 一元 - + not
COND_BP = 5              # 三元 ? :
#: `?:` and `??` share precedence and associate to the right.
COALESCE_BP = 4
COALESCE_OPS = frozenset({"?:", "??"})

#: 词法上是 name、语法上是运算符的关键字。
WORD_OPS = frozenset({"and", "or", "in"})

_LITERALS = {"true": True, "false": False, "null": None}

#: Structural operators map to keys in the rejection table.
_STRUCT_OPS = {
    "#": "bind_pos",
    "@": "bind_join",
    "^": "sort",
    "|": "transform",
    "~>": "transform",
}


def _structural(key: str, loc) -> Unsupported:
    """按结构性拒绝键构造带源码位置的错误。"""
    feature, msg = STRUCTURAL[key]
    return Unsupported(feature, loc, msg)


class Parser:
    """Initialize the token cursor used to build an internal AST."""

    def __init__(self, tokens):
        """复制记号流并将读取位置初始化到开头。"""
        self.t = list(tokens)
        self.i = 0

    # -- 记号流 -----------------------------------------------------------
    def peek(self, k: int = 0):
        """查看当前位置后第 ``k`` 个记号，不推进游标。"""
        j = self.i + k
        return self.t[j] if j < len(self.t) else self.t[-1]

    def next(self):
        """取出当前记号，并在非 EOF 时推进游标。"""
        tok = self.t[self.i]
        if tok.kind != "eof":
            self.i += 1
        return tok

    def eat(self, value: str):
        """确认并消费指定值的记号，否则报告语法错误。"""
        tok = self.peek()
        if tok.value != value:
            raise JxSyntaxError(f"期望 {value!r}，实际 {tok.value!r}", (tok.line, tok.col))
        return self.next()

    # -- 入口 -------------------------------------------------------------
    def parse(self):
        """解析单个表达式并拒绝其后的多余记号。"""
        node = self.expr(0)
        tok = self.peek()
        if tok.kind != "eof":
            raise JxSyntaxError(f"多余内容: {tok.value!r}", (tok.line, tok.col))
        return node

    # -- Pratt 中缀循环 ---------------------------------------------------
    def expr(self, minbp: int):
        """按 Pratt 绑定力循环解析后缀、中缀及条件表达式。"""
        left = self.prefix()
        while True:
            tok = self.peek()
            kind, val = tok.kind, tok.value
            loc = (tok.line, tok.col)

            # Parse calls, indexes, and paths as postfix operators.
            if kind == "op" and val == "(":
                if POSTFIX_BP < minbp:
                    break
                self.next()
                args = self._arglist(")")
                left = ("call", left, args, loc)
                continue
            if kind == "op" and val == "[":
                if POSTFIX_BP < minbp:
                    break
                self.next()
                idx = self.expr(0)
                self.eat("]")
                left = ("index", left, idx, loc)
                continue
            if kind == "op" and val == ".":
                if POSTFIX_BP < minbp:
                    break
                self.next()
                nxt = self.peek()
                if nxt.kind == "op" and nxt.value == "{":
                    # Reject reduce-path syntax before parsing its body.
                    raise _structural("reduce", (nxt.line, nxt.col))
                # Split dotted integer indexes because the lexer reads `5.1` as one number.
                if nxt.kind == "num" and "." in nxt.value and "e" not in nxt.value.lower():
                    head, tail = nxt.value.split(".", 1)
                    if head.isdigit() and tail.isdigit():
                        # Expand the numeric token into two path nodes.
                        self.next()
                        right = ("lit", int(head), (nxt.line, nxt.col))
                        left = ("path", left, right, loc)
                        right2 = ("lit", int(tail), (nxt.line, nxt.col))
                        left = ("path", left, right2, loc)
                        continue
                right = self.expr(POSTFIX_BP)
                left = ("path", left, right, loc)
                continue

            if kind == "op" and val == "..":
                if RANGE_BP < minbp:
                    break
                self.next()
                right = self.expr(RANGE_BP)
                left = ("range", left, right, loc)
                continue

            if kind == "op" and val in COALESCE_OPS:
                # Parse `?:` and `??` at one right-associative precedence.
                if COALESCE_BP < minbp:
                    break
                self.next()
                right = self.expr(COALESCE_BP)
                left = ("bin", val, left, right, loc)
                continue

            if kind == "op" and val == "?":
                if COND_BP < minbp:
                    break
                self.next()
                then = self.expr(0)
                self.eat(":")
                orelse = self.expr(COND_BP)
                left = ("cond", left, then, orelse, loc)
                continue

            # Reject structural operators when they occur in infix position.
            if kind == "op" and val == "{":
                # Reject grouping and aggregation syntax.
                raise _structural("group", loc)
            if kind == "op" and val in _STRUCT_OPS:
                raise _structural(_STRUCT_OPS[val], loc)

            if kind == "op":
                key = val
            elif kind == "name" and val in WORD_OPS:
                key = val
            else:
                key = None
            if key not in BP:
                break
            bp = BP[key]
            if bp < minbp:
                break
            self.next()
            right = self.expr(bp + 1)
            left = ("bin", key, left, right, loc)
        return left

    # -- 前缀 -------------------------------------------------------------
    def prefix(self):
        """解析字面量、名称、容器、函数及一元前缀。"""
        tok = self.next()
        kind, val, loc = tok.kind, tok.value, (tok.line, tok.col)

        if kind == "num":
            return ("lit", _to_number(val), loc)
        if kind == "str":
            return ("lit", pyast.literal_eval(val), loc)
        if kind == "re":
            # The compiler validates regex ownership in the `$match` argument position.
            return ("re", val, loc)
        if kind == "py":
            return ("py", val, loc)
        if kind == "pyblock":
            # Preserve the raw block body for compiler validation.
            return ("pyblock", val, loc)

        if kind == "name":
            if val in _LITERALS:
                return ("lit", _LITERALS[val], loc)
            if val == "not":
                # Treat `not` as a unary operator.
                return ("unary", "not", self.expr(UNARY_BP), loc)
            if val == "function" and self.peek().value == "(":
                return self._lambda(loc)
            return ("name", val, loc)

        if kind == "var":
            return ("var", val, loc)

        if kind == "op":
            if val == "(":
                node = self.expr(0)
                self.eat(")")
                return node
            if val == "[":
                return ("array", self._arglist("]"), loc)
            if val == "{":
                return ("object", self._pairs(), loc)
            if val in ("-", "+"):
                return ("unary", val, self.expr(UNARY_BP), loc)
            if val in _STRUCT_OPS:
                raise _structural(_STRUCT_OPS[val], loc)
            if val == "..":
                raise _structural("range", loc)

        raise JxSyntaxError(f"不支持的起始记号 {val!r}", loc)

    # -- 函数字面量 --------------------------------------------------------
    def _lambda(self, loc):
        """Parse a function literal with variable parameters and an expression body."""
        self.eat("(")
        params = []
        if self.peek().value != ")":
            while True:
                t = self.next()
                if t.kind != "var" or not t.value.startswith("$") \
                        or t.value in ("$", "$$"):
                    raise JxSyntaxError("函数字面量参数必须是 $变量",
                                        (t.line, t.col))
                params.append(t.value[1:])
                if self.peek().value == ",":
                    self.next()
                    continue
                break
        self.eat(")")
        self.eat("{")
        body = self.expr(0)
        self.eat("}")
        return ("lambda", params, body, loc)

    # -- 参数表 / 字面量表 / 对象 ------------------------------------------
    def _arglist(self, closer: str):
        """读取逗号分隔的表达式，直到指定闭合记号。"""
        items = []
        if self.peek().value == closer:
            self.next()
            return items
        items.append(self.expr(0))
        while self.peek().value == ",":
            self.next()
            items.append(self.expr(0))
        self.eat(closer)
        return items

    def _pairs(self):
        """读取对象键值对，并拒绝非字符串字面量键。"""
        pairs = []
        if self.peek().value == "}":
            self.next()
            return pairs
        while True:
            key = self.expr(0)
            # Reject non-string keys because they represent grouping syntax.
            if key[0] != "lit" or not isinstance(key[1], str):
                raise _structural("group", key[-1])
            self.eat(":")
            val = self.expr(0)
            pairs.append((key, val))
            if self.peek().value != ",":
                break
            self.next()
        self.eat("}")
        return pairs


def _to_number(text: str):
    """根据数值文本是否含小数或指数选择浮点或整数转换。"""
    if "." in text or "e" in text or "E" in text:
        return float(text)
    return int(text)


def parse(tokens):
    """Parse a token stream into the internal AST."""
    return Parser(tokens).parse()


def parse_expr(src: str, *, loc_base=(1, 1)):
    """Tokenize and parse source into the internal AST."""
    return parse(lex_tokens(src, loc_base=loc_base))
