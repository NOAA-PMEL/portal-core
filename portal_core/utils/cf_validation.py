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
import json
import os
import re
import xml.etree.ElementTree as ET
import numpy as np

from portal_core.utils.vocabularies import get_file_mtime_ns, resolve_vocabulary_path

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

_FILL_VALUE_ALIAS_RE = re.compile(r"^_*fill[\s_-]*value_*$", re.IGNORECASE)

CF_STANDARD_NAMES_LINK_TEXT = "CF Standard Name Table"
CF_STANDARD_NAMES_LINK_URL = (
    "https://cfconventions.org/Data/cf-standard-names/current/build/cf-standard-name-table.html"
)

_CF_CACHE: Optional[tuple[int, dict]] = None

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

# --------------------------------------------------------------
# Numeric, _FillValue, flag_values, and CF standard-name helpers
# --------------------------------------------------------------
def _parse_numeric(val):
    """Return a float/int if val is numeric (or a numeric string, including CDL 'NaNf'/'-999.0f'), else None."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float, np.number)):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            try:
                return float(s)
            except ValueError:
                if len(s) > 1 and s[-1] in ("f", "F", "d", "D"):
                    try:
                        return float(s[:-1])
                    except ValueError:
                        return None
                return None
    return None


def _is_fill_value_alias(key: str) -> bool:
    return bool(isinstance(key, str) and _FILL_VALUE_ALIAS_RE.match(key.strip()))


def _parse_flag_values(raw: Any) -> set[str]:
    """Normalize a flag_values scalar, list, or comma/space-separated string into canonical tokens."""
    if raw is None:
        return set()
    if hasattr(raw, "tolist"):
        raw = raw.tolist()
    if isinstance(raw, (list, tuple, set)):
        items = raw
    elif isinstance(raw, bytes):
        items = raw.decode("utf-8", errors="replace").replace(",", " ").split()
    else:
        s = str(raw).strip()
        if not s:
            return set()
        items = s.split(",") if "," in s else s.split()

    normalized: set[str] = set()
    for item in items:
        if isinstance(item, bytes):
            item = item.decode("utf-8", errors="replace")
        t = str(item).strip().strip("\x00")
        if not t:
            continue
        num = _parse_numeric(t)
        if isinstance(num, (int, float, np.number)):
            f = float(num)
            if math.isnan(f):
                normalized.add("nan")
            else:
                normalized.add(str(int(f)) if f.is_integer() else str(f))
        else:
            normalized.add(t)
    return normalized


def _extract_var_fill_raw(var: dict) -> tuple[Any, str]:
    """Return (raw_fill_value, field_name) from top-level or extra_attrs, or (None, '_FillValue')."""
    if not isinstance(var, dict):
        return None, "_FillValue"

    top_fill = _blank_to_none(var.get("_FillValue"))
    if top_fill is not None:
        return top_fill, "_FillValue"

    extra = var.get("extra_attrs") or {}
    if "_FillValue" in extra:
        val = _blank_to_none(extra.get("_FillValue"))
        if val is not None:
            return val, "_FillValue"

    for key, raw_val in extra.items():
        if _is_fill_value_alias(key):
            val = _blank_to_none(raw_val)
            if val is not None:
                return val, "_FillValue"

    return None, "_FillValue"


def _fill_values_match(orig_raw: Any, curr_raw: Any, raw_dtype: str | None) -> bool:
    orig_num = _parse_numeric(orig_raw)
    curr_num = _parse_numeric(curr_raw)
    if orig_num is None or curr_num is None:
        return str(orig_raw).strip() == str(curr_raw).strip()

    try:
        dt = np.dtype(raw_dtype) if raw_dtype else None
    except TypeError:
        dt = None

    if dt is not None and (np.issubdtype(dt, np.floating) or np.issubdtype(dt, np.integer)):
        try:
            c1 = dt.type(orig_num)
            c2 = dt.type(curr_num)
            if np.issubdtype(dt, np.floating):
                if np.isnan(c1) and np.isnan(c2):
                    return True
                if np.isnan(c1) != np.isnan(c2):
                    return False
                return bool(c1 == c2 or np.isclose(c1, c2, rtol=1e-6, atol=0.0))
            return bool(c1 == c2)
        except (TypeError, ValueError, OverflowError):
            pass

    if isinstance(orig_num, float) and isinstance(curr_num, float):
        if math.isnan(orig_num) and math.isnan(curr_num):
            return True
        return bool(orig_num == curr_num or math.isclose(orig_num, curr_num, rtol=1e-6, atol=0.0))
    return orig_num == curr_num


def _get_cf_standard_names(fallback_dir: Optional[str] = None) -> dict:
    """Load and mtime-cache CF standard names (JSON or XML) from the vocabulary store."""
    global _CF_CACHE
    assets_dir = fallback_dir or os.path.join(os.path.dirname(__file__), "..", "assets")
    json_path = resolve_vocabulary_path("cf_standard_names.json", fallback_dir=assets_dir)
    xml_path = resolve_vocabulary_path("cf-standard-name-table.xml", fallback_dir=assets_dir)
    mtime_ns = get_file_mtime_ns(json_path) or get_file_mtime_ns(xml_path)

    if isinstance(_CF_CACHE, tuple) and _CF_CACHE[0] == mtime_ns:
        return _CF_CACHE[1]

    try:
        if json_path.is_file():
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _CF_CACHE = (mtime_ns, data)
                return data

        cf_dict = {}
        tree = ET.parse(xml_path)
        root = tree.getroot()

        for entry in root.findall("entry"):
            name = entry.get("id")
            units = entry.findtext("canonical_units")
            if name and units:
                cf_dict[name] = units

        for alias in root.findall("alias"):
            alias_name = alias.get("id")
            target_name = alias.findtext("entry_id")
            if alias_name and target_name and target_name in cf_dict:
                cf_dict[alias_name] = cf_dict[target_name]

        _CF_CACHE = (mtime_ns, cf_dict)
        return cf_dict
    except Exception as e:
        print(f"CF LOCAL READ ERROR: {e}")
        return {}