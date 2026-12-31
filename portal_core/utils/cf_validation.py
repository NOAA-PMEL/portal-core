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
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Optional, Sequence
import json
import os
import re
import xml.etree.ElementTree as ET
import numpy as np

try:
    from cf_units import Unit
except ImportError:  # pragma: no cover
    Unit = None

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
_FILL_ATTR_RE = re.compile(r"^_*(?:fill|missing)[\s_-]*value_*$", re.IGNORECASE)

_ISO8601_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")

_SPATIAL_AXIS_MIN_FIELDS = {
    "X": "geospatial_lon_min",
    "Y": "geospatial_lat_min",
    "Z": "geospatial_vertical_min",
}

_AXIS_ORDER = {"T": 0, "Z": 1, "Y": 2, "X": 3}

_UNITS_METADATA_TEMPERATURE_VALUES = (
    "temperature: on_scale",
    "temperature: difference",
    "temperature: unknown",
)

_CF_CELL_METHODS = frozenset({
    "point",
    "sum",
    "mean",
    "maximum",
    "minimum",
    "mid_range",
    "standard_deviation",
    "variance",
    "mode",
    "median",
})

_CELL_METHOD_ENTRY_RE = re.compile(
    r"(?:^|(?<=\s|\)))([A-Za-z0-9_]+(?:\s*:\s*[A-Za-z0-9_]+)*)\s*:\s*([A-Za-z_]+)"
)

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

    if not json_path.is_file() and not xml_path.is_file():
        _CF_CACHE = (mtime_ns, {})
        return {}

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

# --------------------------------------------------------------
# Pure CF Conventions validators (spatial/temporal, dimensions,
# _FillValue vs. array, flag_values, numeric bounds, temperature
# units_metadata, cell_methods, and ancillary_variables)
# --------------------------------------------------------------
def _singleton_spatial_bounds(current: dict) -> set:
    dimension_sizes = {
        dimension.get("name"): dimension.get("size")
        for dimension in current.get("dimensions") or []
        if isinstance(dimension, dict) and dimension.get("name") is not None
    }
    dimensions_by_axis = {axis: set() for axis in _SPATIAL_AXIS_MIN_FIELDS}
    for variable in current.get("variables") or []:
        if not isinstance(variable, dict):
            continue
        axis = variable.get("axis")
        if not isinstance(axis, str):
            continue
        axis = axis.strip().upper()
        if axis not in dimensions_by_axis:
            continue

        dimensions = variable.get("dimensions")
        if isinstance(dimensions, str):
            dimensions = dimensions.split()
        if isinstance(dimensions, (list, tuple)):
            dimensions_by_axis[axis].update(
                name for name in dimensions if isinstance(name, str)
            )

    return {
        _SPATIAL_AXIS_MIN_FIELDS[axis]
        for axis, dimension_names in dimensions_by_axis.items()
        if dimension_names and all(
            isinstance(dimension_sizes.get(name), int)
            and not isinstance(dimension_sizes.get(name), bool)
            and 0 <= dimension_sizes[name] <= 1
            for name in dimension_names
        )
    }


def _parse_iso8601_utc(val: Any) -> Optional[datetime]:
    """Return a timezone-aware UTC datetime if val matches strict YYYY-MM-DDThh:mm:ssZ, else None."""
    if isinstance(val, bytes):
        val = val.decode(errors="replace")
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not _ISO8601_UTC_RE.match(s):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _dimension_order_problems(
    variables: list[dict],
    non_string_char_roles: frozenset[str] = frozenset({"dm"}),
) -> list[Problem]:
    """
    CF §2.4:
    1. Every dimension referenced by a variable (excluding trailing string-length
       and bounds vertex dimensions) must exist as a variable in the file.
    2. Arbitrary dimensions belong to the left of spatiotemporal dimensions, and
       spatiotemporal dimensions should appear in (T, Z, Y, X) order based on each
       coordinate variable's `axis` attribute.
    """
    problems: list[Problem] = []

    var_to_axis: dict[str, str] = {}
    var_to_dims: dict[str, list[str]] = {}
    for v in variables:
        v_name = v.get("name")
        if not v_name:
            continue
        axis_val = (
            v.get("axis")
            or (v.get("extra_attrs") or {}).get("axis")
            or (v.get("attributes") or {}).get("axis")
            or ""
        )
        var_to_axis[v_name] = str(axis_val).strip().upper()

        v_raw_dims = v.get("dimensions") or []
        var_to_dims[v_name] = (
            v_raw_dims.strip().split() if isinstance(v_raw_dims, str) else list(v_raw_dims)
        )

    bounds_vars = {
        str(
            v.get("bounds")
            or (v.get("extra_attrs") or {}).get("bounds")
            or (v.get("attributes") or {}).get("bounds")
            or ""
        ).strip()
        for v in variables
    } - {""}

    for var in variables:
        name = var.get("name") or "(unnamed)"
        dims = var_to_dims.get(name) or []

        dtype = str(var.get("dtype") or "").lower()
        is_string_char_var = (
            var.get("var_type") not in non_string_char_roles
            and (dtype in {"|s1", "s1", "char"} or dtype.startswith(("|s", "s", "<u", ">u")))
        )
        has_trailing_dim = is_string_char_var or name in bounds_vars
        trailing_dim = (
            [dims[-1]]
            if dims
            and has_trailing_dim
            and (len(dims) > 1 or is_string_char_var)
            and var_to_axis.get(dims[-1]) not in _AXIS_ORDER
            else []
        )
        check_dims = dims[:-1] if trailing_dim else dims

        coords_raw = (
            var.get("coordinates")
            or (var.get("extra_attrs") or {}).get("coordinates")
            or (var.get("attributes") or {}).get("coordinates")
            or ""
        )
        coord_names = (
            coords_raw.strip().split()
            if isinstance(coords_raw, str)
            else list(coords_raw or [])
        )
        aux_coord_dims = {
            d
            for c_name in coord_names
            for d in var_to_dims.get(c_name, ())
        }

        for dim in check_dims:
            if not isinstance(dim, str) or not dim:
                continue
            if dim in var_to_dims or dim in aux_coord_dims:
                continue

            problems.append(Problem(
                scope=VARIABLE,
                var_name=name,
                field="dimensions",
                severity=ERROR,
                message=(
                    f"Dimension '{dim}' referenced by '{name}' does not exist as a "
                    "variable in the file."
                ),
                invalid_value=dim,
            ))

        other_dims = [d for d in check_dims if var_to_axis.get(d) not in _AXIS_ORDER]
        st_dims = sorted(
            (d for d in check_dims if var_to_axis.get(d) in _AXIS_ORDER),
            key=lambda d: _AXIS_ORDER[var_to_axis[d]],
        )

        if not st_dims:
            continue

        expected_dims = other_dims + st_dims + trailing_dim

        if dims != expected_dims:
            expected_str = " ".join(expected_dims)
            problems.append(Problem(
                scope=VARIABLE,
                var_name=name,
                field="dimensions",
                severity=WARNING,
                message=(
                    f"Spatiotemporal dimensions should be in (T, Z, Y, X) "
                    f"order with any other dimensions to their left. Expected '({expected_str})'."
                ),
                valid_options=[expected_str],
            ))

    return problems


def _fill_value_data_mismatch_problems(
    variables: list[dict],
    original_variables: list[dict] | None,
) -> list[Problem]:
    """
    Allow users to assign a missing _FillValue or remove a forbidden _FillValue
    from a coordinate variable, while flagging an ERROR if an existing _FillValue
    is changed to a different value (or stripped from a non-coordinate variable)
    that no longer matches the raw data array.
    """
    if not original_variables:
        return []

    orig_by_name = {
        v["name"]: v
        for v in original_variables
        if isinstance(v, dict) and v.get("name")
    }
    problems: list[Problem] = []

    for var in variables:
        if not isinstance(var, dict):
            continue
        name = var.get("name")
        if not name or name not in orig_by_name:
            continue

        orig_var = orig_by_name[name]
        orig_fill, _ = _extract_var_fill_raw(orig_var)
        curr_fill, field_name = _extract_var_fill_raw(var)
        var_type = (var.get("var_type") or "").strip().lower()
        raw_dtype = var.get("dtype") or orig_var.get("dtype")

        if orig_fill is None:
            if curr_fill is not None:
                observed = var.get("observed_values") or orig_var.get("observed_values") or []
                in_observed = any(
                    _fill_values_match(obs_val, curr_fill, raw_dtype)
                    for obs_val in observed
                )
                if in_observed:
                    msg = (
                        f"Adding _FillValue = {curr_fill} updates the metadata header only—"
                        f"raw array values are not modified. {curr_fill} already appears "
                        f"in this variable's data array. Tools with auto-masking enabled will "
                        f"treat those existing {curr_fill} values as missing data."
                    )
                else:
                    msg = (
                        f"Adding _FillValue = {curr_fill} updates the metadata header only—"
                        f"raw array values are not modified. Tools with auto-masking enabled "
                        f"will treat any values matching {curr_fill} as missing data."
                    )
                problems.append(
                    Problem(
                        scope=VARIABLE,
                        var_name=name,
                        field=field_name,
                        severity=WARNING,
                        message=msg,
                    )
                )
            continue

        if curr_fill is None:
            if var_type == "coordinate":
                continue
            problems.append(
                Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=field_name,
                    severity=ERROR,
                    message=(
                        f"_FillValue ({orig_fill}) was removed, but the data array was "
                        f"encoded with {orig_fill} as its fill value. Because this portal "
                        f"does not modify scientific data values, remove or replace the "
                        f"fill values in your NetCDF file on your end and re-upload."
                    ),
                )
            )
        elif not _fill_values_match(orig_fill, curr_fill, raw_dtype):
            problems.append(
                Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=field_name,
                    severity=ERROR,
                    message=(
                        f"_FillValue was changed from {orig_fill} to {curr_fill}, which "
                        f"does not match the fill values in the data array. Because this "
                        f"portal does not modify scientific data values, update _FillValue "
                        f"and the data array in your NetCDF file on your end and re-upload."
                    ),
                )
            )

    return problems


def _flag_data_values_problems(variables: list[dict]) -> list[Problem]:
    """
    CF §3.5: verify that every non-fill value present in a flag variable's data
    array is declared in its `flag_values` attribute.
    """
    problems: list[Problem] = []

    for var in variables:
        observed = var.get("observed_values")
        if not observed:
            continue

        name = var.get("name") or "(unnamed)"
        raw_flag_values = (
            var.get("flag_values")
            or (var.get("extra_attrs") or {}).get("flag_values")
            or (var.get("attributes") or {}).get("flag_values")
        )
        declared = _parse_flag_values(raw_flag_values)
        if not declared:
            continue

        fill_val = (
            var.get("_FillValue")
            or (var.get("extra_attrs") or {}).get("_FillValue")
            or (var.get("attributes") or {}).get("_FillValue")
        )
        fill_set = _parse_flag_values(fill_val)

        unexpected = []
        for val in observed:
            norm = next(iter(_parse_flag_values(val)), str(val))
            if norm not in declared and norm not in fill_set:
                unexpected.append(norm)

        if unexpected:
            unexpected_str = ", ".join(unexpected)
            problems.append(Problem(
                scope=VARIABLE,
                var_name=name,
                field="flag_values",
                severity=ERROR,
                message=(
                    f"Data for '{name}' contains value(s) not listed in "
                    f"flag_values: {unexpected_str}."
                ),
            ))

    return problems


def _numeric_attr_problems(var: dict) -> list[Problem]:
    """
    CF §2.5.1 / §2.5.2 numeric attribute checks for a single variable:
    1. _FillValue, missing_value, valid_min, valid_max parse cleanly and fit variable dtype.
    2. All fill/missing attributes (e.g., _FillValue and missing_value) agree in value.
    3. valid_min < valid_max when both are present.
    """
    problems: list[Problem] = []
    name = var.get("name")
    raw_dtype = var.get("dtype")
    if not raw_dtype:
        return problems

    try:
        dt = np.dtype(raw_dtype)
    except TypeError:
        return problems

    if not (np.issubdtype(dt, np.integer) or np.issubdtype(dt, np.floating)):
        return problems

    extra = var.get("extra_attrs") or {}
    attrs_to_check: dict[str, object] = {}

    if var.get("_FillValue") is not None:
        attrs_to_check["_FillValue"] = var["_FillValue"]
    for k in ("valid_min", "valid_max"):
        if var.get(k) is not None:
            attrs_to_check[k] = var[k]
        elif k in extra:
            attrs_to_check[k] = extra[k]

    for k, v in extra.items():
        if _FILL_ATTR_RE.match(k):
            attrs_to_check[k] = v

    parsed_fill_values: dict[str, int | float] = {}
    parsed_attrs: dict[str, int | float] = {}

    for attr_name, raw_val in attrs_to_check.items():
        if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
            continue

        num = _parse_numeric(raw_val)
        if num is None:
            problems.append(Problem(
                scope=VARIABLE,
                var_name=name,
                field=attr_name,
                severity=ERROR,
                message=f"'{attr_name}' must be a numeric value matching {dt.name}, not '{raw_val}'.",
                invalid_value=str(raw_val),
            ))
            continue

        if np.issubdtype(dt, np.integer):
            info = np.iinfo(dt)
            if isinstance(num, (float, np.floating)) and not math.isfinite(float(num)):
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=attr_name,
                    severity=ERROR,
                    message=f"'{attr_name}' ({raw_val}) cannot be NaN or infinite for integer type {dt.name}.",
                    invalid_value=str(raw_val),
                ))
                continue
            if isinstance(num, (float, np.floating)) and not float(num).is_integer():
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=attr_name,
                    severity=ERROR,
                    message=f"'{attr_name}' ({raw_val}) cannot have a fractional value for integer type {dt.name}.",
                    invalid_value=str(raw_val),
                ))
                continue
            if not (info.min <= num <= info.max):
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=attr_name,
                    severity=ERROR,
                    message=f"'{attr_name}' ({raw_val}) is out of range for {dt.name} ({info.min} to {info.max}).",
                    invalid_value=str(raw_val),
                ))
                continue

        elif np.issubdtype(dt, np.floating):
            info = np.finfo(dt)
            if math.isfinite(num) and not (info.min <= num <= info.max):
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=attr_name,
                    severity=ERROR,
                    message=f"'{attr_name}' ({raw_val}) overflows {dt.name} range.",
                    invalid_value=str(raw_val),
                ))
                continue

        parsed_attrs[attr_name] = num
        if _FILL_ATTR_RE.match(attr_name):
            parsed_fill_values[attr_name] = num

    if len(parsed_fill_values) > 1:
        items = list(parsed_fill_values.items())
        ref_name, ref_raw = items[0]
        ref_val = dt.type(ref_raw)

        for other_name, other_raw in items[1:]:
            other_val = dt.type(other_raw)
            both_nan = math.isnan(ref_val) and math.isnan(other_val)
            if not both_nan and ref_val != other_val:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=name,
                    field=other_name,
                    severity=ERROR,
                    message=f"'{other_name}' ({other_raw}) must equal '{ref_name}' ({ref_raw}).",
                ))

    if "valid_min" in parsed_attrs and "valid_max" in parsed_attrs:
        vmin = dt.type(parsed_attrs["valid_min"])
        vmax = dt.type(parsed_attrs["valid_max"])
        if not (math.isnan(vmin) or math.isnan(vmax)) and vmin > vmax:
            problems.append(Problem(
                scope=VARIABLE,
                var_name=name,
                field="valid_min",
                severity=ERROR,
                message=(
                    f"'valid_min' ({parsed_attrs['valid_min']}) must be less than "
                    f"'valid_max' ({parsed_attrs['valid_max']})."
                ),
            ))

    return problems


def _is_temperature_variable(
    name: str,
    var: dict,
    parameter_map: Optional[dict[str, str]] = None,
) -> bool:
    if var.get("var_type") in {"qc", "dm", "instrument", "coordinate"}:
        return False

    for attr in ("standard_name", "long_name"):
        val = var.get(attr)
        if isinstance(val, str) and "temperature" in val.strip().lower():
            return True

    if parameter_map:
        mapped = parameter_map.get(str(name).strip().upper(), "")
        if mapped.endswith("temperature") or "temperature" in mapped:
            return True

    units = var.get("units")
    if Unit is not None and isinstance(units, str) and units.strip():
        try:
            u = Unit(units.strip())
            if u.is_convertible(Unit("K")):
                return True
        except ValueError:
            pass

    return False


def _temperature_units_metadata_problems(
    name: str,
    var: dict,
    parameter_map: Optional[dict[str, str]] = None,
) -> list[Problem]:
    """
    CF §3.1.2 (v1.11+): variables representing temperature quantities should define
    `units_metadata` as one of 'temperature: on_scale', 'temperature: difference',
    or 'temperature: unknown'.
    """
    if not _is_temperature_variable(name, var, parameter_map=parameter_map):
        return []

    extra_attrs = var.get("extra_attrs")
    attrs = extra_attrs if isinstance(extra_attrs, dict) else {}
    raw_val = (
        var.get("units_metadata")
        if var.get("units_metadata") is not None
        else attrs.get("units_metadata")
    )

    if isinstance(raw_val, bytes):
        raw_val = raw_val.decode(errors="replace")
    val = raw_val.strip() if isinstance(raw_val, str) else None

    if not val:
        link_text = "CF Conventions §3.1.2"
        return [Problem(
            scope=VARIABLE,
            var_name=name,
            field="units_metadata",
            severity=WARNING,
            message=(
                f"Variable '{name}' represents a temperature quantity and should "
                f"include a 'units_metadata' attribute set to one of: "
                f"{', '.join(repr(v) for v in _UNITS_METADATA_TEMPERATURE_VALUES)} "
                f"({link_text})."
            ),
            valid_options=list(_UNITS_METADATA_TEMPERATURE_VALUES),
            link_text=link_text,
            link_url="https://cfconventions.org/Data/cf-conventions/cf-conventions-1.11/cf-conventions.html#temperature-units",
        )]

    if val not in _UNITS_METADATA_TEMPERATURE_VALUES:
        return [Problem(
            scope=VARIABLE,
            var_name=name,
            field="units_metadata",
            severity=WARNING,
            message=(
                f"'units_metadata' should be one of: "
                f"{', '.join(repr(v) for v in _UNITS_METADATA_TEMPERATURE_VALUES)}."
            ),
            invalid_value=val,
            valid_options=list(_UNITS_METADATA_TEMPERATURE_VALUES),
        )]

    return []


def _cell_methods_problems(variables: list[dict]) -> list[Problem]:
    """
    CF §7.3 / Appendix E:
    Verify every `<name>: <method>` entry in `cell_methods` references an existing
    dimension or coordinate variable and uses a valid CF Appendix E method.
    """
    known_names: set[str] = set()
    for var in variables or []:
        if not isinstance(var, dict):
            continue
        v_name = var.get("name")
        if isinstance(v_name, str) and v_name.strip():
            v_name = v_name.strip()
            axis_val = str(
                var.get("axis")
                or (var.get("extra_attrs") or {}).get("axis")
                or (var.get("attributes") or {}).get("axis")
                or ""
            ).strip().upper()
            if var.get("var_type") == "coordinate" or axis_val in _AXIS_ORDER:
                known_names.add(v_name)

        raw_dims = var.get("dimensions")
        if isinstance(raw_dims, (list, tuple)):
            dims = [str(d).strip() for d in raw_dims if str(d).strip()]
        elif isinstance(raw_dims, str):
            dims = raw_dims.strip().split()
        else:
            dims = []
        known_names.update(dims)

    problems: list[Problem] = []
    for var in variables or []:
        if not isinstance(var, dict):
            continue
        extra_attrs = var.get("extra_attrs") or {}
        attributes = var.get("attributes") or {}
        raw_cm = (
            var.get("cell_methods")
            if var.get("cell_methods") is not None
            else extra_attrs.get("cell_methods")
            if "cell_methods" in extra_attrs
            else attributes.get("cell_methods")
        )
        if isinstance(raw_cm, bytes):
            raw_cm = raw_cm.decode(errors="replace")
        if raw_cm is None or (isinstance(raw_cm, str) and not raw_cm.strip()):
            continue

        var_name = var.get("name") or "(unnamed)"
        if not isinstance(raw_cm, str):
            problems.append(Problem(
                scope=VARIABLE,
                var_name=var_name,
                field="cell_methods",
                severity=WARNING,
                message="cell_methods must be a string of '<name>: <method>' entries (CF §7.3).",
                invalid_value=raw_cm if isinstance(raw_cm, (int, float, bool)) else None,
            ))
            continue

        cm_text = raw_cm.strip()
        stripped_text = re.sub(r"\([^)]*\)", " ", cm_text)
        matches = list(_CELL_METHOD_ENTRY_RE.finditer(stripped_text))

        if not matches:
            problems.append(Problem(
                scope=VARIABLE,
                var_name=var_name,
                field="cell_methods",
                severity=WARNING,
                message=(
                    f"Invalid cell_methods syntax '{cm_text}'. Expected '<name>: <method>' "
                    f"(valid CF Appendix E methods: {', '.join(sorted(_CF_CELL_METHODS))}; CF §7.3)."
                ),
                invalid_value=cm_text,
            ))
            continue

        residual = stripped_text
        for m in reversed(matches):
            residual = residual[:m.start()] + " " + residual[m.end():]
        if residual.strip():
            problems.append(Problem(
                scope=VARIABLE,
                var_name=var_name,
                field="cell_methods",
                severity=WARNING,
                message=(
                    f"Could not parse all entries in cell_methods '{cm_text}'. "
                    "Use '<name>: <method>' format separated by spaces (CF §7.3)."
                ),
                invalid_value=cm_text,
            ))
            continue

        for m in matches:
            names_part = m.group(1)
            method = m.group(2).strip().lower()

            for ref_name in (part.strip() for part in names_part.split(":")):
                if ref_name not in known_names:
                    problems.append(Problem(
                        scope=VARIABLE,
                        var_name=var_name,
                        field="cell_methods",
                        severity=WARNING,
                        message=(
                            f"'{ref_name}' in cell_methods is not an existing dimension or "
                            "coordinate variable in the file (CF §7.3)."
                        ),
                        invalid_value=ref_name,
                    ))

            if method not in _CF_CELL_METHODS:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=var_name,
                    field="cell_methods",
                    severity=WARNING,
                    message=(
                        f"'{m.group(2).strip()}' is not a valid CF Appendix E cell method. "
                        f"Expected one of: {', '.join(sorted(_CF_CELL_METHODS))} (CF §7.3)."
                    ),
                    invalid_value=m.group(2).strip(),
                    valid_options=sorted(_CF_CELL_METHODS),
                ))

    return problems


def _ancillary_reference_problems(variables: list[dict]) -> list[Problem]:
    variable_names = {
        var.get("name")
        for var in variables
        if isinstance(var.get("name"), str)
    }
    problems = []

    for var in variables:
        extra_attrs = var.get("extra_attrs")
        if not isinstance(extra_attrs, dict):
            continue

        for field in ("ancillary_variable", "ancillary_variables"):
            value = extra_attrs.get(field)
            if value is None:
                continue
            if hasattr(value, "tolist"):
                value = value.tolist()
            values = value if isinstance(value, (list, tuple)) else [value]
            references = []
            for item in values:
                if isinstance(item, bytes):
                    item = item.decode()
                references.extend(str(item).replace(",", " ").split())

            missing = list(dict.fromkeys(
                name for name in references if name not in variable_names
            ))
            if missing:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=var.get("name") or "(unnamed)",
                    field=field,
                    message=(
                        f"Referenced variable(s) not found: {', '.join(missing)}."
                    ),
                ))

    return problems


def _get_ancillary_list(var: dict) -> list[str]:
    raw = (
        var.get("ancillary_variables")
        or (var.get("extra_attrs") or {}).get("ancillary_variables")
        or (var.get("attributes") or {}).get("ancillary_variables")
        or ""
    )
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return str(raw).strip().split()

# --------------------------------------------------------------
# Framework-level entry point & dict deduplication
# --------------------------------------------------------------
def dedup_problems(problems: list[Problem | dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize Problem items to fresh dicts and deduplicate exact/severity duplicates."""
    by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in problems or []:
        p = asdict(item) if isinstance(item, Problem) else dict(item)
        key = (
            p.get("scope"),
            p.get("var_name"),
            p.get("field"),
            p.get("field_part"),
            p.get("severity"),
            p.get("message"),
        )
        if key not in by_key:
            by_key[key] = p
    return list(by_key.values())


def _get_var_attr(var: dict[str, Any], key: str) -> Any:
    val = var.get(key)
    if val not in (None, ""):
        return val
    extra = var.get("extra_attrs")
    if isinstance(extra, dict):
        ev = extra.get(key)
        if ev not in (None, ""):
            return ev
    attrs = var.get("attributes")
    if isinstance(attrs, dict):
        av = attrs.get(key)
        if av not in (None, ""):
            return av
    return None


def _parse_finite_float(val: Any) -> tuple[Optional[float], bool]:
    try:
        num = float(str(val).strip())
    except (TypeError, ValueError):
        return None, False
    if not math.isfinite(num):
        return None, False
    return num, True


def validate_cf_metadata(
    current: dict[str, Any],
    original: dict[str, Any] | None = None,
    *,
    global_extra_keys: list[str] | None = None,
    filename: str | None = None,
) -> list[dict[str, Any]]:
    """
    Domain-agnostic CF Conventions validator for NetcdfPortalEngine.
    Returns deduplicated, JSON-serializable Problem dicts.
    """
    if not isinstance(current, dict):
        return []

    problems: list[Problem] = []
    global_attrs = current.get("global_attributes") or {}
    extra_global = global_attrs.get("extra_global_attrs") or {}
    variables = current.get("variables") or []
    original_variables = (
        original.get("variables") if isinstance(original, dict) else None
    )

    if global_extra_keys:
        problems.extend(_duplicate_extra_key_problems(global_extra_keys, scope=GLOBAL))

    # CF §2.6.1 Conventions global attribute check (matches extra_global_attrs rows)
    conventions = extra_global.get("Conventions")
    if conventions is None or not str(conventions).strip():
        problems.append(Problem(
            scope=GLOBAL,
            field="Conventions",
            field_part="value",
            severity=WARNING,
            kind="missing",
            message="Missing recommended CF global attribute 'Conventions' (e.g., 'CF-1.8').",
        ))
    elif "cf" not in str(conventions).lower():
        problems.append(Problem(
            scope=GLOBAL,
            field="Conventions",
            field_part="value",
            severity=WARNING,
            message=f"'Conventions' ({conventions}) does not reference CF.",
            invalid_value=str(conventions),
        ))

    # Universal ISO-8601 UTC timestamp checks
    parsed_times: dict[str, datetime] = {}
    for field_name in ("date_created", "time_coverage_start", "time_coverage_end"):
        raw_val = global_attrs.get(field_name)
        if raw_val is None or str(raw_val).strip() == "":
            continue
        dt = _parse_iso8601_utc(raw_val)
        if dt is None:
            problems.append(Problem(
                scope=GLOBAL,
                field=field_name,
                severity=WARNING,
                message=f"'{field_name}' should use ISO-8601 UTC format (YYYY-MM-DDThh:mm:ssZ).",
                invalid_value=str(raw_val),
            ))
        else:
            parsed_times[field_name] = dt

    if (
        "time_coverage_start" in parsed_times
        and "time_coverage_end" in parsed_times
        and parsed_times["time_coverage_start"] > parsed_times["time_coverage_end"]
    ):
        problems.append(Problem(
            scope=GLOBAL,
            field="time_coverage_start",
            also_fields=("time_coverage_end",),
            severity=ERROR,
            message="'time_coverage_start' must be less than or equal to 'time_coverage_end'.",
        ))

    # Universal spatial bounds numeric & ordering checks (equal min==max allowed for moorings)
    numeric_globals: dict[str, float] = {}
    for field_name in (
        "geospatial_lat_min",
        "geospatial_lat_max",
        "geospatial_lon_min",
        "geospatial_lon_max",
        "geospatial_vertical_min",
        "geospatial_vertical_max",
    ):
        raw_val = global_attrs.get(field_name)
        if raw_val is None or str(raw_val).strip() == "":
            continue
        num, ok = _parse_finite_float(raw_val)
        if not ok or num is None:
            problems.append(Problem(
                scope=GLOBAL,
                field=field_name,
                severity=ERROR,
                message=f"'{field_name}' must be a valid finite number.",
                invalid_value=str(raw_val),
            ))
            continue
        numeric_globals[field_name] = num
        if field_name.startswith("geospatial_lat_") and not (-90.0 <= num <= 90.0):
            problems.append(Problem(
                scope=GLOBAL,
                field=field_name,
                severity=ERROR,
                message=f"'{field_name}' ({raw_val}) must be between -90 and 90 degrees.",
                invalid_value=str(raw_val),
            ))
        elif field_name.startswith("geospatial_lon_") and not (-180.0 <= num <= 360.0):
            problems.append(Problem(
                scope=GLOBAL,
                field=field_name,
                severity=ERROR,
                message=f"'{field_name}' ({raw_val}) must be between -180 and 360 degrees.",
                invalid_value=str(raw_val),
            ))

    for min_field, max_field in (
        ("geospatial_lat_min", "geospatial_lat_max"),
        ("geospatial_vertical_min", "geospatial_vertical_max"),
    ):
        if (
            min_field in numeric_globals
            and max_field in numeric_globals
            and numeric_globals[min_field] > numeric_globals[max_field]
        ):
            problems.append(Problem(
                scope=GLOBAL,
                field=min_field,
                also_fields=(max_field,),
                severity=ERROR,
                message=f"'{min_field}' must be less than or equal to '{max_field}'.",
            ))

    # Cross-variable CF checks
    problems.extend(_dimension_order_problems(variables))
    problems.extend(_fill_value_data_mismatch_problems(variables, original_variables))
    problems.extend(_flag_data_values_problems(variables))
    problems.extend(_cell_methods_problems(variables))
    problems.extend(_ancillary_reference_problems(variables))

    # Optional vocabulary table (only enforced if a CF standard name file is available)
    cf_table = _get_cf_standard_names()

    for var in variables:
        if not isinstance(var, dict):
            continue
        var_name = var.get("name") or "(unnamed)"

        problems.extend(_numeric_attr_problems(var))
        problems.extend(_temperature_units_metadata_problems(var_name, var))

        # CF §4 axis attribute check
        raw_axis = _get_var_attr(var, "axis")
        if raw_axis is not None:
            axis_val = str(raw_axis).strip()
            if axis_val not in _AXIS_ORDER:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=var_name,
                    field="axis",
                    severity=ERROR,
                    message=f"CF 'axis' ({axis_val}) must be one of: T, Z, Y, X.",
                    invalid_value=axis_val,
                    valid_options=["T", "Z", "Y", "X"],
                ))

        # CF §3.5 flag_values / flag_meanings pairing
        raw_flag_values = _get_var_attr(var, "flag_values")
        raw_flag_meanings = _get_var_attr(var, "flag_meanings")
        if raw_flag_values is not None:
            declared_flags = _parse_flag_values(raw_flag_values)
            if raw_flag_meanings is None:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=var_name,
                    field="flag_meanings",
                    severity=WARNING,
                    kind="missing",
                    message="'flag_values' is defined without corresponding 'flag_meanings'.",
                ))
            elif declared_flags:
                meanings_list = (
                    [str(m).strip() for m in raw_flag_meanings if str(m).strip()]
                    if isinstance(raw_flag_meanings, (list, tuple))
                    else str(raw_flag_meanings).strip().split()
                )
                if len(meanings_list) != len(declared_flags):
                    problems.append(Problem(
                        scope=VARIABLE,
                        var_name=var_name,
                        field="flag_meanings",
                        also_fields=("flag_values",),
                        severity=ERROR,
                        message=(
                            f"'flag_meanings' has {len(meanings_list)} item(s), "
                            f"but 'flag_values' declares {len(declared_flags)}."
                        ),
                    ))

        # CF §3.3 standard_name + optional UDUNITS convertibility check
        raw_std = _get_var_attr(var, "standard_name")
        if raw_std is not None and cf_table:
            std_name = str(raw_std).strip()
            if std_name not in cf_table:
                problems.append(Problem(
                    scope=VARIABLE,
                    var_name=var_name,
                    field="standard_name",
                    severity=ERROR,
                    message=f"'{std_name}' is not in the CF Standard Name Table.",
                    invalid_value=std_name,
                    link_text=CF_STANDARD_NAMES_LINK_TEXT,
                    link_url=CF_STANDARD_NAMES_LINK_URL,
                ))
            else:
                raw_units = _get_var_attr(var, "units")
                canonical_units = cf_table[std_name]
                if raw_units is not None and canonical_units and Unit is not None:
                    try:
                        parsed_unit = Unit(str(raw_units).strip())
                        canonical_unit = Unit(str(canonical_units))
                        is_ref_time = (
                            std_name == "time"
                            and str(canonical_units) == "s"
                            and parsed_unit.is_time_reference()
                        )
                        if not is_ref_time and not parsed_unit.is_convertible(canonical_unit):
                            problems.append(Problem(
                                scope=VARIABLE,
                                var_name=var_name,
                                field="units",
                                severity=ERROR,
                                message=(
                                    f"Units '{raw_units}' are not convertible to canonical "
                                    f"CF units '{canonical_units}' for '{std_name}'."
                                ),
                                invalid_value=str(raw_units),
                            ))
                    except ValueError:
                        problems.append(Problem(
                            scope=VARIABLE,
                            var_name=var_name,
                            field="units",
                            severity=ERROR,
                            message=f"'{raw_units}' is not a valid UDUNITS string.",
                            invalid_value=str(raw_units),
                        ))

    return dedup_problems(problems)