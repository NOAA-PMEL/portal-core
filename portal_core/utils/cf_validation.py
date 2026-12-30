"""
Reusable CF / NetCDF metadata validation primitives for portal-core.

Holds domain-agnostic building blocks shared across NetCDF portals:
- severity/scope constants and the immutable `Problem` dataclass
- normalization helpers (`_labels_for`, `_blank_to_none`, `_clean`, `_clean_variable`)
- Pydantic error humanizers and duplicate extra-key checks
- UI read/grouping helpers for global fields and variable cards
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any, Optional, Sequence

# --------------------------------------------------------------
# Constants
# --------------------------------------------------------------
ERROR = "error"
WARNING = "warning"

GLOBAL = "global"
VARIABLE = "variable"

VARIABLE_STRING_FIELDS = (
    "_FillValue",
    "flag_values",
    "flag_meanings",
    "axis",
    "standard_name",
    "units",
)


@dataclass(frozen=True)  # frozen=True makes it immutable.
class Problem:
    scope: str
    field: str
    message: str
    severity: str = ERROR
    kind: str = "invalid"
    var_name: Optional[str] = None
    invalid_value: Any = None
    valid_options: Optional[list] = None
    also_fields: tuple = ()
    link_text: Optional[str] = None
    link_url: Optional[str] = None
    field_part: Optional[str] = None

    @property
    def key(self):
        """Identity for de-duplication: one problem per input part per record."""
        return (self.scope, self.var_name, self.field, self.field_part)


# --------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------
def _labels_for(model) -> dict:
    """Pull the human labels off the SQLAlchemy column info dicts."""
    return {
        c.name: (c.info or {}).get("label", c.name)
        for c in model.__table__.columns
    }


def _blank_to_none(value):
    """
    An empty text input arrives as '' and pydantic happily accepts '' for a
    required str, so blanks have to become None before validating or nothing
    is ever reported as missing.
    """
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _clean(d: dict) -> dict:
    """Blank-strip a dict of raw form/DB values."""
    return {k: _blank_to_none(v) for k, v in (d or {}).items()}


def _clean_variable(
    var: dict,
    string_fields: Sequence[str] = VARIABLE_STRING_FIELDS,
) -> dict:
    """Blank-strip, then stringify the columns the DB stores as text."""
    cleaned = _clean(var)
    dimensions = cleaned.get("dimensions")
    if isinstance(dimensions, (list, tuple)):
        cleaned["dimensions"] = " ".join(str(dimension) for dimension in dimensions)
    for name in string_fields:
        value = cleaned.get(name)
        if value is not None and not isinstance(value, str):
            cleaned[name] = str(value)
    return cleaned


# --------------------------------------------------------------
# Turning pydantic errors into Problems
# --------------------------------------------------------------
def _humanize(err: dict, labels: dict) -> str:
    """
    Pydantic's default messages are accurate but not addressed to anyone.
    Rewrite the two or three that come up constantly; pass the rest through.
    """
    loc = err.get("loc") or ()
    name = loc[0] if loc else None
    label = labels.get(name, name)
    etype = err.get("type", "")
    msg = err.get("msg", "")

    if etype == "missing" or err.get("input", "__sentinel__") is None:
        return f"{label} is required."

    if etype == "enum":
        options = msg.split("should be", 1)[-1].strip()
        return f"{label} must be {options}."

    if etype.startswith("float") or etype.startswith("int"):
        return f"{label} must be a number"

    return msg.removeprefix("Value error, ")


def _fields_named_in(message: str, known: set) -> list:
    """
    Model-level validators have no field location, so attribute them by which
    known field names appear in the message.
    """
    hits = [f for f in known if f in message]
    return sorted(hits, key=lambda f: (-len(f), message.index(f)))


def _problems_from_error(
    err: dict,
    scope: str,
    labels: dict,
    known: set,
    var_name: Optional[str] = None,
) -> list:
    loc = err.get("loc") or ()
    message = _humanize(err, labels)
    is_missing = err.get("type") == "missing" or err.get("input", "__s__") is None

    if loc:
        return [
            Problem(
                scope=scope,
                var_name=var_name,
                field=str(loc[0]),
                message=message,
                kind="missing" if is_missing else "invalid",
                invalid_value=err.get("input"),
            )
        ]

    named = _fields_named_in(err.get("msg", ""), known)
    if not named:
        return [Problem(scope=scope, var_name=var_name, field="_record", message=message)]

    primary = named[-1] if len(named) > 1 else named[0]
    others = tuple(f for f in named if f != primary)
    return [
        Problem(
            scope=scope,
            var_name=var_name,
            field=primary,
            message=message,
            also_fields=others,
        )
    ]


# --------------------------------------------------------------
# Duplicate extra-attribute key check
# --------------------------------------------------------------
def _duplicate_extra_key_problems(
    raw_keys: list[str],
    scope: str,
    var_name: Optional[str] = None,
) -> list[Problem]:
    """Flag exact duplicate keys in extra-attribute UI rows before dict() collapses them."""
    cleaned = [k.strip() for k in (raw_keys or []) if isinstance(k, str) and k.strip()]
    return [
        Problem(
            scope=scope,
            var_name=var_name,
            field=key,
            field_part="key",
            severity=ERROR,
            message=(
                f"Duplicate attribute '{key}' appears {count} times. "
                "NetCDF files cannot have duplicate attribute names; remove or rename one row."
            ),
            invalid_value=key,
        )
        for key, count in Counter(cleaned).items()
        if count > 1
    ]


# --------------------------------------------------------------
# Read helpers for the UI layer
# --------------------------------------------------------------
def blocks_submission(problems: list) -> bool:
    return any(p["severity"] == ERROR for p in problems or [])


def count_problems(problems: list) -> dict:
    problems = problems or []
    return {
        "errors": sum(1 for p in problems if p["severity"] == ERROR),
        "warnings": sum(1 for p in problems if p["severity"] == WARNING),
    }


def global_problems_by_field(problems: list) -> dict:
    """Top-level global fields only (excludes extra_global_attrs rows)."""
    out = {}
    for p in problems or []:
        if p["scope"] != GLOBAL or p.get("field_part") is not None:
            continue
        for target in (p["field"], *(p.get("also_fields") or ())):
            existing = out.get(target)
            if existing is None or (existing["severity"] != ERROR and p["severity"] == ERROR):
                out[target] = p
    return out


def global_extra_problems_by_field(problems: list) -> dict:
    """
    {attr_name: {'key': problem, 'value': problem}} for extra_global_attrs rows.
    Keeps `also_fields` on the same `field_part` ('key' -> 'key', 'value' -> 'value').
    """
    out: dict = {}
    for p in problems or []:
        if p["scope"] != GLOBAL or p.get("field_part") is None:
            continue
        part = p["field_part"]
        for target in (p["field"], *(p.get("also_fields") or ())):
            slot = out.setdefault(target, {})
            existing = slot.get(part)
            if existing is None or (existing["severity"] != ERROR and p["severity"] == ERROR):
                slot[part] = p
    return out


def variable_problems_by_name(problems: list) -> dict:
    """{var_name: {field_name: list[problem]}} -- keyed to match nc-vars-store names."""
    out: dict = {}

    def add_problem(fields: dict, field: str, problem: dict) -> None:
        bucket = fields.setdefault(field, [])
        if problem not in bucket:
            bucket.append(problem)
            bucket.sort(key=lambda item: 0 if item["severity"] == ERROR else 1)

    for p in problems or []:
        if p["scope"] != VARIABLE:
            continue
        fields = out.setdefault(p["var_name"], {})
        add_problem(fields, p["field"], p)
        for other in p.get("also_fields") or ():
            add_problem(fields, other, p)
    return out


def error_count_by_variable(problems: list) -> dict:
    """{var_name: n} -- drives the count pill on a collapsed variable card."""
    counts: dict = {}
    for p in problems or []:
        if p["scope"] == VARIABLE and p["severity"] == ERROR:
            counts[p["var_name"]] = counts.get(p["var_name"], 0) + 1
    return counts


def warning_count_by_variable(problems: list) -> dict:
    """{var_name: n} -- drives the warning count pill on a variable card."""
    counts: dict = {}
    for p in problems or []:
        if p["scope"] == VARIABLE and p["severity"] == WARNING:
            counts[p["var_name"]] = counts.get(p["var_name"], 0) + 1
    return counts