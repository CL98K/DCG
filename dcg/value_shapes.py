"""Immutable wrappers and shape checks for Table snapshots."""
from collections.abc import Sequence
from types import MappingProxyType


class _FrozenList(Sequence):
    """Expose tuple-backed values as an immutable, list-compatible sequence."""
    __slots__ = ("_items",)
    __hash__ = None

    def __init__(self, values=()):
        """将输入值收集到内部元组以提供只读序列视图。"""
        object.__setattr__(self, "_items", tuple(values))

    def __setattr__(self, name, value):
        """拒绝修改实例属性以保持包装内容不可变。"""
        raise TypeError("Table 数据只读")

    def __getitem__(self, index):
        """通过内部元组按索引或切片读取元素。"""
        return self._items[index]

    def __len__(self):
        """返回内部元素数量。"""
        return len(self._items)

    def __iter__(self):
        """返回内部元素的迭代器。"""
        return iter(self._items)

    def __eq__(self, other):
        """与列表、元组或同类包装按元素内容比较。"""
        if isinstance(other, (list, tuple, _FrozenList)):
            return self._items == tuple(other)
        return NotImplemented

    def __ne__(self, other):
        """按相等比较结果取反，并保留不支持比较的结果。"""
        result = self.__eq__(other)
        return NotImplemented if result is NotImplemented else not result


def freeze_value(value):
    """Recursively freeze built-in containers, preserving custom objects."""
    if isinstance(value, dict):
        return MappingProxyType({key: freeze_value(item)
                                 for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(freeze_value(item) for item in value)
    if isinstance(value, set):
        return frozenset(freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(freeze_value(item) for item in value)
    return value


def is_json_array(value):
    """Recognize built-in arrays and the snapshot list wrapper."""
    return type(value) is list or type(value) is tuple or isinstance(value, _FrozenList)


def is_json_object(value):
    """Recognize built-in objects and the snapshot mapping wrapper."""
    return type(value) is dict or isinstance(value, MappingProxyType)
