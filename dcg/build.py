# -*- coding: utf-8 -*-
"""提供 `python -m dcg.build` 的命令行入口。"""
from .codegen import _main

if __name__ == "__main__":
    raise SystemExit(_main())
