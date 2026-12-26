"""按平台加载可选 Rust 后端，并暴露其加载状态。"""

import glob
import importlib.machinery
import importlib.util
import os
import platform
import sys
import warnings

_HERE = os.path.dirname(os.path.abspath(__file__))

# macOS 架构专属产物使用的共同前后缀。
_MACOS_PREFIX = "_accel-macos-"
_MACOS_SUFFIX = ".abi3.so"

# 加载后校验这些符号并保留已有导出。
REQUIRED_EXPORTS = (
    "av", "cl", "ds", "du", "eu", "fb", "fgi", "fms", "fnm", "mn", "mx", "pgi",
    "tms", "ud", "ue", "zp",
)

_state = {
    "loaded": False,
    "path": None,
    "error": None,
    "candidates": [],
    "missing": [],
}


def _missing_exports(module):
    """`module` 上缺失的必需导出（按 `REQUIRED_EXPORTS` 的顺序）。"""
    return [n for n in REQUIRED_EXPORTS if not hasattr(module, n)]


def _check_exports(module, filename, path):
    """加载时检查必需导出；缺失时警告并记录，但返回原模块。"""
    missing = _missing_exports(module)
    _state["missing"] = missing
    if missing:
        warnings.warn(
            "Rust 加速后端 %s 缺 %d 个导出符号：%s。源码要求 %d 个：%s。"
            "该二进制很可能比源码旧（重建时只更新了本平台的产物？），"
            "缺失的算子会退化为 AttributeError 而不是纯 Python —— 请重新构建。"
            "产物：%s"
            % (filename, len(missing), missing, len(REQUIRED_EXPORTS),
               list(REQUIRED_EXPORTS), path),
            RuntimeWarning,
            stacklevel=3,
        )
    return module


def _candidates():
    """目录里所有看起来像加速产物的文件（按名字排序，便于报错复现）。"""
    names = set()
    for pattern in ("_accel*.pyd", "_accel*.so"):
        names.update(os.path.basename(p) for p in glob.glob(os.path.join(_HERE, pattern)))
    return sorted(names)


def _load(filename):
    """按文件路径加载扩展模块；文件不存在返回 None，加载失败发警告后返回 None。"""
    path = os.path.join(_HERE, filename)
    if not os.path.isfile(path):
        return None
    name = __name__ + "._accel"
    try:
        loader = importlib.machinery.ExtensionFileLoader(name, path)
        spec = importlib.util.spec_from_file_location(name, path, loader=loader)
        module = importlib.util.module_from_spec(spec)
        # 缓存模块对象以便后续按标准名称访问。
        sys.modules[name] = module
        loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - 坏二进制可能抛 OSError/ImportError/...
        sys.modules.pop(name, None)
        _state["error"] = "%s: %s" % (type(exc).__name__, exc)
        warnings.warn(
            "Rust 加速后端加载失败（%s），已退回纯 Python 路径。文件：%s；"
            "同目录候选：%s。原因：%s: %s"
            % (filename, path, _candidates() or "无", type(exc).__name__, exc),
            RuntimeWarning,
            stacklevel=2,
        )
        return None
    _state["loaded"] = True
    _state["path"] = path
    return _check_exports(module, filename, path)


def _macos_artifact_name(machine=None):
    """返回当前 macOS 架构的产物名；不支持的架构返回 None。"""
    m = (platform.machine() if machine is None else machine).lower()
    if m in ("arm64", "aarch64"):
        return "_accel-macos-arm64.abi3.so"
    if m in ("x86_64", "amd64", "x64"):
        return "_accel-macos-x64.abi3.so"
    return None


def status():
    """返回加载状态、候选文件、错误和已加载模块缺失的导出。"""
    return {
        "loaded": bool(_state["loaded"]),
        "path": _state["path"],
        "error": _state["error"],
        "candidates": _candidates(),
        "missing": list(_state["missing"]),
    }


if sys.platform == "darwin":
    _wanted = _macos_artifact_name()
    _accel = _load(_wanted) if _wanted else None
    if _accel is None:
        # 精确名称不可用时按排序尝试同族产物。
        family = sorted(
            n for n in _candidates()
            if n.startswith(_MACOS_PREFIX) and n.endswith(_MACOS_SUFFIX))
        if family and _wanted not in family:
            _accel = _load(family[0])
            if _accel is not None:
                warnings.warn(
                    "macOS 加速产物名与期望不符：期望 %s，实际加载 %s。"
                    "请用当前 build_accel.py 重新构建，旧名字的二进制可能是上一次的构建"
                    % (_wanted, family[0]),
                    RuntimeWarning,
                    stacklevel=2,
                )
    if _accel is None and _state["error"] is None:
        # 报告名称不匹配的候选文件以区别于未编译。
        _found = _candidates()
        if _found:
            _state["error"] = (
                "macOS 加速产物未找到：期望 %s（platform.machine()=%s），"
                "同目录候选：%s"
                % (_wanted or "未知架构产物", platform.machine(), _found)
            )
            warnings.warn(
                "Rust 加速后端加载失败（找不到期望的 macOS 产物 %s，"
                "platform.machine()=%s），已退回纯 Python 路径。"
                "同目录候选：%s。请按本机架构重新构建产物。"
                % (_wanted or "未知架构产物", platform.machine(), _found),
                RuntimeWarning,
                stacklevel=2,
            )
else:
    try:
        from . import _accel  # noqa: F401  (标准导入：Linux → _accel.abi3.so，Windows → _accel.pyd)
    except ImportError as _exc:
        _accel = None
        _state["error"] = "%s: %s" % (type(_exc).__name__, _exc)
        if _candidates():
            # 已存在产物却导入失败时发出警告而不静默回退。
            warnings.warn(
                "Rust 加速后端导入失败（%s），已退回纯 Python 路径。候选：%s；原因：%s"
                % (_exc, _candidates(), _exc),
                RuntimeWarning,
                stacklevel=2,
            )
    else:
        _state["loaded"] = True
        _state["path"] = getattr(_accel, "__file__", None)
        # 标准导入也校验导出以发现过期产物。
        _check_exports(
            _accel,
            os.path.basename(_state["path"] or "_accel"),
            _state["path"],
        )
