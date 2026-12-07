# ---------------------------------------------------------------------------
# IntegrateAI transform runtime
#
# Standard library only, no `from __future__` imports: this file is copied
# verbatim into every generated connector, so the in-app preview and the
# delivered connector run exactly the same code.
# ---------------------------------------------------------------------------

import datetime as _dt


class TransformError(ValueError):
    """A value could not be transformed (bad date, non-numeric string, ...)."""


# -- reading and writing records ----------------------------------------------


def get_path(record, path):
    """Value at a dotted path ("address.city"), or None if any part is missing."""
    value = record
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def is_empty(value):
    return value is None or value == "" or value == [] or value == {}


def put(out, path, value, default=None):
    """Set a dotted path in `out`.

    Empty values fall back to `default`; if still empty the field is left out of
    the payload entirely (we never send nulls the target did not ask for).
    """
    if is_empty(value):
        value = default
    if is_empty(value):
        return
    node = out
    *parents, last = path.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value


# -- conditions -----------------------------------------------------------------


def check(record, field, op, value=None):
    """Evaluate one condition rule against a source record."""
    actual = get_path(record, field)
    if op == "empty":
        return is_empty(actual)
    if op == "not_empty":
        return not is_empty(actual)
    if op == "equals":
        return actual == value
    if op == "not_equals":
        return actual != value
    if op == "in":
        return actual in value
    if op == "not_in":
        return actual not in value
    if op == "contains":
        return isinstance(actual, (str, list)) and value in actual
    if op in ("gt", "gte", "lt", "lte"):
        if actual is None:
            return False
        try:
            if op == "gt":
                return actual > value
            if op == "gte":
                return actual >= value
            if op == "lt":
                return actual < value
            return actual <= value
        except TypeError:
            return False
    raise TransformError(f"unknown condition operator {op!r}")


# -- one-to-one transforms --------------------------------------------------------


def copy(value):
    return value


def lowercase(value):
    return value.lower() if isinstance(value, str) else value


def uppercase(value):
    return value.upper() if isinstance(value, str) else value


def strip(value):
    return value.strip() if isinstance(value, str) else value


def to_string(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def to_int(value):
    if is_empty(value):
        return None
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise TransformError(f"cannot convert {value!r} to an integer") from None
    if not number.is_integer():
        raise TransformError(f"{value!r} is not a whole number")
    return int(number)


def to_float(value):
    if is_empty(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise TransformError(f"cannot convert {value!r} to a number") from None


_TRUE = {"true", "1", "yes", "y", "on"}
_FALSE = {"false", "0", "no", "n", "off"}


def to_bool(value):
    if is_empty(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise TransformError(f"cannot convert {value!r} to true/false")


def map_values(value, values, fallback=None):
    """Look the value up in a table, e.g. {"active": "ACTIVE", "churned": "CLOSED"}."""
    if value is None:
        return None
    key = to_string(value)
    return values.get(key, fallback)


def _parse_date(value, from_format):
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    try:
        if from_format == "iso":
            return _dt.datetime.fromisoformat(str(value).strip())
        if from_format == "epoch":
            return _dt.datetime.fromtimestamp(float(value), tz=_dt.timezone.utc)
        return _dt.datetime.strptime(str(value).strip(), from_format)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TransformError(f"cannot read {value!r} as a date ({from_format}): {exc}") from None


def date_format(value, to_format, from_format="iso"):
    """Re-format a date/time. Formats: "iso", "date" (YYYY-MM-DD), "epoch", or strftime."""
    if is_empty(value):
        return None
    moment = _parse_date(value, from_format)
    if to_format == "iso":
        return moment.isoformat()
    if to_format == "date":
        return moment.date().isoformat()
    if to_format == "epoch":
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=_dt.timezone.utc)
        return int(moment.timestamp())
    return moment.strftime(to_format)


# -- one-to-many, many-to-one, zero-to-one ------------------------------------------


def split(value, parts, separator=None):
    """Split one value into exactly `parts` values.

    The last part keeps the remainder ("Grace Brewster Hopper" → "Grace",
    "Brewster Hopper"); missing parts are None. separator=None splits on runs
    of whitespace.
    """
    if is_empty(value):
        return [None] * parts
    pieces = [p.strip() for p in str(value).strip().split(separator, parts - 1)]
    return pieces + [None] * (parts - len(pieces))


def concat(values, separator=" "):
    """Join several values, skipping empty ones."""
    texts = [to_string(v) for v in values if not is_empty(v)]
    return separator.join(texts) if texts else None


def constant(value):
    return value


def case(record, rules):
    """First rule whose `when` holds gives the value: a fixed value or another field's value.

    rules: [{"when": {"field", "op", "value"}, "then": {"value": X} | {"field": path}}]
    Returns None when no rule matches (the line's default then applies).
    """
    for rule in rules:
        when = rule["when"]
        if check(record, when["field"], when["op"], when.get("value")):
            then = rule["then"]
            if then.get("field") is not None:
                return get_path(record, then["field"])
            return then.get("value")
    return None
