"""Internal immutable containers used by Table snapshots.

Only these DCG-owned wrappers extend the runtime's JSON array/object shapes;
arbitrary user Sequence/Mapping implementations retain their prior treatment.
"""
from collections.abc import Sequence
from types import MappingProxyType


class _FrozenList(Sequence):
    """Tuple-backed immutable list shape with list-compatible equality."""
    __slots__ = ("_items",)
    __hash__ = None

    def __init__(self, values=()):
        object.__setattr__(self, "_items", tuple(values))

    def __setattr__(self, name, value):
        raise TypeError("Table 数据只读")

    def __getitem__(self, index):
        return self._items[index]

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def __eq__(self, other):
        if isinstance(other, (list, tuple, _FrozenList)):
            return self._items == tuple(other)
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        return NotImplemented if result is NotImplemented else not result


def freeze_value(value):
    """Copy/freeze built-in containers while preserving custom object values."""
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
    """Recognize built-in JSON arrays and Table's immutable list wrapper."""
    return type(value) is list or type(value) is tuple or isinstance(value, _FrozenList)


def is_json_object(value):
    """Recognize built-in JSON objects and Table's immutable dict wrapper."""
    return type(value) is dict or isinstance(value, MappingProxyType)
