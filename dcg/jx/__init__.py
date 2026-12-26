# -*- coding: utf-8 -*-
"""JSONata parsing, policy checks, and compilation to the DCG IR."""
from .compiler import (
    RESERVED_PREFIX,
    analyze_py_segment,
    chain_ir,
    compile_ast,
    compile_expr,
    compile_py_block,
    parse_path_chain,
    split_chain,
)
from .lexer import JxSyntaxError, lex
from .parser import parse_expr
from .paths import FIELD_REF, count_symbolic, parse_chain, parse_path
from .policy import HIGHER_ORDER, NONDETERMINISTIC, ROW_FUNCS, Unsupported
from .registry import Registry, default_registry

__all__ = [
    "compile_expr",
    "compile_ast",
    "Unsupported",
    "Registry",
    "default_registry",
    "analyze_py_segment",
    "compile_py_block",
    "parse_expr",
    "lex",
    "JxSyntaxError",
    "ROW_FUNCS",
    "HIGHER_ORDER",
    "NONDETERMINISTIC",
    # Shared path helpers keep compilation and code generation consistent.
    "parse_path",
    "parse_chain",
    "parse_path_chain",
    "split_chain",
    "chain_ir",
    "FIELD_REF",
    "count_symbolic",
    # This prefix reserves the generated placeholder namespace.
    "RESERVED_PREFIX",
]
