from __future__ import annotations

import pytest

from integrateai.mapping import runtime as rt


def test_get_path_nested_and_missing():
    record = {"a": {"b": {"c": 1}}, "x": "flat"}
    assert rt.get_path(record, "a.b.c") == 1
    assert rt.get_path(record, "x") == "flat"
    assert rt.get_path(record, "a.missing") is None
    assert rt.get_path(record, "x.deeper") is None  # walking into a non-dict


def test_put_creates_nesting_and_skips_empty():
    out = {}
    rt.put(out, "address.city", "Paris")
    rt.put(out, "nothing", None)
    rt.put(out, "blank", "")
    rt.put(out, "zero", 0)  # 0 and False are real values
    rt.put(out, "flag", False)
    assert out == {"address": {"city": "Paris"}, "zero": 0, "flag": False}


def test_put_uses_default_for_empty():
    out = {}
    rt.put(out, "last_name", None, default="Unknown")
    rt.put(out, "kept", "value", default="ignored")
    assert out == {"last_name": "Unknown", "kept": "value"}


@pytest.mark.parametrize("op, value, record, expected", [
    ("equals", "US", {"c": "US"}, True),
    ("equals", "US", {"c": "GB"}, False),
    ("not_equals", "US", {"c": "GB"}, True),
    ("empty", None, {"c": ""}, True),
    ("empty", None, {}, True),
    ("not_empty", None, {"c": "x"}, True),
    ("in", ["US", "CA"], {"c": "CA"}, True),
    ("not_in", ["US", "CA"], {"c": "GB"}, True),
    ("contains", "@", {"c": "a@b.c"}, True),
    ("contains", "@", {"c": 5}, False),
    ("gt", 10, {"c": 11}, True),
    ("gte", 10, {"c": 10}, True),
    ("lt", 10, {"c": None}, False),
    ("lte", 10, {"c": "text"}, False),  # incomparable → False, not a crash
])
def test_check(op, value, record, expected):
    assert rt.check(record, "c", op, value) is expected


def test_check_unknown_operator():
    with pytest.raises(rt.TransformError):
        rt.check({}, "c", "regex", ".*")


@pytest.mark.parametrize("value, parts, separator, expected", [
    ("Ada Lovelace", 2, None, ["Ada", "Lovelace"]),
    ("Grace Brewster Hopper", 2, None, ["Grace", "Brewster Hopper"]),  # remainder kept
    ("  Ada   Lovelace ", 2, None, ["Ada", "Lovelace"]),
    ("Cher", 2, None, ["Cher", None]),
    ("", 2, None, [None, None]),
    (None, 3, None, [None, None, None]),
    ("London, UK", 2, ",", ["London", "UK"]),
])
def test_split(value, parts, separator, expected):
    assert rt.split(value, parts, separator) == expected


def test_concat_skips_empty():
    assert rt.concat(["Ada", None, "", "Lovelace"]) == "Ada Lovelace"
    assert rt.concat(["a", "b"], separator="-") == "a-b"
    assert rt.concat([None, ""]) is None
    assert rt.concat([1, True]) == "1 true"


@pytest.mark.parametrize("value, to_format, from_format, expected", [
    ("2024-01-15T10:30:00Z", "date", "iso", "2024-01-15"),
    ("2024-01-15T10:30:00+00:00", "%d/%m/%Y", "iso", "15/01/2024"),
    ("15/01/2024", "date", "%d/%m/%Y", "2024-01-15"),
    ("2024-01-15", "epoch", "iso", 1705276800),
    (1705276800, "date", "epoch", "2024-01-15"),
    ("2024-01-15", "iso", "iso", "2024-01-15T00:00:00"),
    (None, "date", "iso", None),
])
def test_date_format(value, to_format, from_format, expected):
    assert rt.date_format(value, to_format, from_format) == expected


def test_date_format_bad_value():
    with pytest.raises(rt.TransformError, match="as a date"):
        rt.date_format("yesterday", "date")


@pytest.mark.parametrize("fn, value, expected", [
    (rt.to_int, "42", 42),
    (rt.to_int, "42.0", 42),
    (rt.to_int, 7.0, 7),
    (rt.to_int, True, 1),
    (rt.to_int, "", None),
    (rt.to_float, "9.5", 9.5),
    (rt.to_bool, "Yes", True),
    (rt.to_bool, "0", False),
    (rt.to_bool, 2, True),
    (rt.to_string, False, "false"),
    (rt.to_string, 12, "12"),
    (rt.lowercase, "ADA@X.COM", "ada@x.com"),
    (rt.uppercase, "gb", "GB"),
    (rt.strip, "  x ", "x"),
    (rt.lowercase, None, None),
])
def test_conversions(fn, value, expected):
    assert fn(value) == expected


@pytest.mark.parametrize("fn, value", [(rt.to_int, "4.5"), (rt.to_int, "abc"), (rt.to_float, "x"), (rt.to_bool, "maybe")])
def test_conversion_errors(fn, value):
    with pytest.raises(rt.TransformError):
        fn(value)


def test_map_values():
    table = {"active": "ACTIVE", "1": "one", "true": "yes"}
    assert rt.map_values("active", table) == "ACTIVE"
    assert rt.map_values(1, table) == "one"  # keys are text, as in JSON
    assert rt.map_values(True, table) == "yes"
    assert rt.map_values("other", table) is None
    assert rt.map_values("other", table, fallback="UNKNOWN") == "UNKNOWN"


def test_runtime_is_stdlib_only():
    """The runtime is copied into generated connectors, so it must not import the app."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(rt.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in getattr(node, "names", [])
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported <= {"datetime"}, imported
    assert not any(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in ast.walk(tree))
