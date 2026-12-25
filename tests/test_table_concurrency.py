"""Concurrency contracts for Table cache, schema-local slots, and release."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import dcg.table as table_module

from dcg.table import Table, bind, prepare


ROWS = [{"id": i, "group": i % 3} for i in range(30)]


def test_concurrent_index_build_is_singleton_and_complete():
    table = Table(ROWS)

    def build(_):
        return table.index("id")

    with ThreadPoolExecutor(max_workers=12) as pool:
        indexes = list(pool.map(build, range(100)))

    assert len({id(index) for index in indexes}) == 1
    assert indexes[0].g(29)["group"] == 2
    assert len(table._indexes) == 1


def test_concurrent_prepare_and_bind_keep_slots_schema_local():
    table = Table(ROWS)
    table.index("id")
    table.index("group", strategy="all")
    id_specs = [{"table": "r", "key": "id"}]
    group_specs = [{"table": "r", "key": "group", "strategy": "all"}]

    def prepare_id(_):
        return prepare(id_specs, {"r": table}, release=False)["r"]

    def bind_group(_):
        return bind(group_specs, {"r": table})["r"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        views = list(pool.map(prepare_id, range(40)))
        group_views = list(pool.map(bind_group, range(40)))

    assert all(view.s0.g(29)["id"] == 29 for view in views)
    assert all(view.s0.a(1) and len(view.s0.a(1)) == 10 for view in group_views)
    assert not hasattr(table, "s0")


def test_release_is_idempotent_and_serialized_with_index_build():
    table = Table(ROWS, keep_rows=False)

    def build(_):
        return table.index("id")

    with ThreadPoolExecutor(max_workers=8) as pool:
        indexes = list(pool.map(build, range(20)))
        table.release()

    assert len({id(index) for index in indexes}) == 1
    assert table.rows is None
    # Existing indexes remain usable after rows are released.
    assert indexes[0].g(4)["group"] == 1


def test_different_index_keys_build_concurrently(monkeypatch):
    table = Table(ROWS)
    first_entered = Event()
    second_entered = Event()
    allow_first = Event()
    original = table_module._IndexDict

    class ObservedIndex(original):
        def __init__(self, owner, key, mode="strict", strategy="one"):
            if key == "id":
                first_entered.set()
                assert allow_first.wait(5)
            elif key == "group":
                second_entered.set()
            super().__init__(owner, key, mode, strategy)

    monkeypatch.setattr(table_module, "_IndexDict", ObservedIndex)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(table.index, "id")
        assert first_entered.wait(5)
        second = pool.submit(table.index, "group", strategy="all")
        try:
            assert second_entered.wait(5), "different cache keys were serialized"
            assert len(second.result(timeout=5).a(1)) == 10
        finally:
            allow_first.set()
        assert first.result(timeout=5).g(29)["group"] == 2


def test_release_waits_for_reserved_index_build_and_blocks_new_misses(monkeypatch):
    table = Table(ROWS, keep_rows=False)
    build_entered = Event()
    allow_build = Event()
    release_called = Event()
    original = table_module._IndexDict

    class ObservedIndex(original):
        def __init__(self, owner, key, mode="strict", strategy="one"):
            if key == "id":
                build_entered.set()
                assert allow_build.wait(5)
            super().__init__(owner, key, mode, strategy)

    class ObservedTable(Table):
        def release(self):
            release_called.set()
            return super().release()

    monkeypatch.setattr(table_module, "_IndexDict", ObservedIndex)
    table = ObservedTable(ROWS, keep_rows=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        builder = pool.submit(table.index, "id")
        assert build_entered.wait(5)
        releaser = pool.submit(table.release)
        assert release_called.wait(5)
        assert not releaser.done()
        allow_build.set()
        index = builder.result(timeout=5)
        releaser.result(timeout=5)

    assert table.rows is None
    assert table.index("id") is index
    try:
        table.index("group")
    except RuntimeError as exc:
        assert "已释放" in str(exc)
    else:
        raise AssertionError("release must prevent new cache misses")


def test_table_rows_and_indexed_values_are_deeply_read_only_snapshots():
    original = [{"id": 1, "meta": {"tags": ["a"]}}]
    table = Table(original)
    index = table.index("id")

    # Mutating caller-owned containers after construction cannot stale indexes.
    original[0]["id"] = 2
    original[0]["meta"]["tags"].append("b")
    assert index.g(1)["id"] == 1
    assert index.g(1)["meta"]["tags"] == ("a",)
    assert index.g(2) is None

    row = index.g(1)
    try:
        row["id"] = 3
    except TypeError:
        pass
    else:
        raise AssertionError("indexed dict rows must be read-only")
    try:
        row["meta"]["tags"].append("c")
    except AttributeError:
        pass
    else:
        raise AssertionError("nested list values must be read-only")
    try:
        table.rows[0] = {}
    except TypeError:
        pass
    else:
        raise AssertionError("Table row container must be read-only")


def test_table_rows_property_cannot_be_reassigned():
    table = Table([{"id": 1}])
    try:
        table.rows = []
    except AttributeError:
        pass
    else:
        raise AssertionError("Table.rows must not be assignable")


def test_failed_unique_index_builds_release_per_key_lock_entries():
    table = Table(ROWS)

    for key in range(100):
        try:
            table._index_for(("test", key), lambda: (_ for _ in ()).throw(ValueError("boom")))
        except ValueError as exc:
            assert str(exc) == "boom"
        else:
            raise AssertionError("failed builder must propagate its exception")

    assert table._build_locks == {}
    result = table._index_for(("test", "retry"), lambda: "ok")
    assert result == "ok"
    assert table._build_locks == {}


def test_failed_builder_keeps_shared_entry_until_reserved_waiter_retries():
    table = Table(ROWS)
    first_entered = Event()
    fail_first = Event()
    attempts = []
    ck = ("test", "shared-failure")

    def build():
        attempts.append(None)
        if len(attempts) == 1:
            first_entered.set()
            assert fail_first.wait(5)
            raise ValueError("first attempt")
        return object()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(table._index_for, ck, build)
        assert first_entered.wait(5)
        second = pool.submit(table._index_for, ck, build)
        with table._state_changed:
            assert table._state_changed.wait_for(lambda: table._active_builds == 2, timeout=5)
        fail_first.set()
        try:
            first.result(timeout=5)
        except ValueError as exc:
            assert str(exc) == "first attempt"
        else:
            raise AssertionError("first builder must fail")
        result = second.result(timeout=5)

    assert len(attempts) == 2
    assert table._indexes[ck] is result
    assert table._build_locks == {}
