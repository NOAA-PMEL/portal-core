from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import netCDF4 as nc
import numpy as np
import xarray as xr
from sqlalchemy import select

from portal_core.models.metadata import (
    NetcdfDimension,
    NetcdfGlobalAttributes,
    NetcdfVariable,
)
from portal_core.utils.logger import app_logger as log
from portal_core.utils.metadata_diff import UNIVERSAL_GLOBAL_ATTR_FIELDS, _coerce_enum
from portal_core.utils.submission_db_utils import (
    get_oads_metadata_id,
    get_or_create_oads_metadata_id,
)

GLOBAL_ATTRIBUTES = "global_attributes"
OG_NETCDF_METADATA = "og_netcdf_metadata"
DIMENSIONS = "dimensions"
VARIABLES = "variables"

VARIABLE_STRING_FIELDS = (
    "_FillValue",
    "flag_values",
    "flag_meanings",
    "axis",
    "standard_name",
    "long_name",
    "units",
)

NUMERIC_GLOBAL_FIELDS = {
    "geospatial_lat_min",
    "geospatial_lat_max",
    "geospatial_lon_min",
    "geospatial_lon_max",
    "geospatial_vertical_min",
    "geospatial_vertical_max",
}

VARIABLE_EXCLUDE = {"id", "oads_metadata_id"}
VARIABLE_FIELDS = tuple(
    c.name for c in NetcdfVariable.__table__.columns if c.name not in VARIABLE_EXCLUDE
)
VARIABLE_COLUMN_NAMES = set(VARIABLE_FIELDS)

_FILL_VALUE_ALIAS_RE = re.compile(r"^_*fill_?value_*$", re.IGNORECASE)
_FILL_OR_MISSING_KEY_RE = re.compile(
    r"^_*fill_?value_*$|^_*missing_?value_*$", re.IGNORECASE
)


def _pop_fill_value_alias(attribute_dict: dict) -> Any:
    """Pop canonical '_FillValue' or any underscore/casing variant (e.g. '_FillValue_')."""
    if "_FillValue" in attribute_dict:
        return attribute_dict.pop("_FillValue")
    for key in list(attribute_dict.keys()):
        if isinstance(key, str) and _FILL_VALUE_ALIAS_RE.match(key.strip()):
            return attribute_dict.pop(key)
    return None


def _normalize_nc_var_attr(value: Any) -> Any:
    """Preserve floating-point NaN variable attributes as CDL strings ('NaNf' / 'NaN')."""
    if isinstance(value, np.ndarray):
        if value.ndim <= 1 and value.size == 1 and np.issubdtype(value.dtype, np.floating):
            scalar = value.reshape(())[()]
            if np.isnan(scalar):
                return "NaNf" if isinstance(scalar, (np.float16, np.float32)) else "NaN"
        if np.issubdtype(value.dtype, np.floating) and np.isnan(value).any():
            is_f32 = value.dtype in (np.dtype("float16"), np.dtype("float32"))
            nan_token = "NaNf" if is_f32 else "NaN"
            return [
                nan_token if (isinstance(x, (float, np.floating)) and math.isnan(float(x))) else x
                for x in value.tolist()
            ]
        return value
    if isinstance(value, np.floating) and np.isnan(value):
        return "NaNf" if isinstance(value, (np.float16, np.float32)) else "NaN"
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    return value


class NetcdfParser:
    """
    Generic CF-Conventions NetCDF metadata parser.

    Subclasses (or NetcdfPortalEngine) can customize domain behavior via:
      - `portal_global_attrs`: tuple of portal-specific first-class global attribute names
      - `ROLE_ATTR_SPECS`: mapping of `var_type -> tuple of peeled variable attributes`
      - `normalize_global_attrs(global_info)`
      - `infer_variable_type(name, var)`
      - `extract_observed_values(name, var_type, var)`
      - `postprocess_variables(variables)`
    """

    UNIVERSAL_GLOBAL_ATTRS: tuple[str, ...] = UNIVERSAL_GLOBAL_ATTR_FIELDS
    portal_global_attrs: tuple[str, ...] = ()

    EXTRA_GLOBAL_ATTRS = "extra_global_attrs"
    SIZE = "size"
    UNLIMITED = "unlimited"
    OBSERVED_VALUES = "observed_values"

    COORDINATE = "coordinate"
    DATA = "data"

    NAME = "name"
    VAR_TYPE = "var_type"
    DTYPE = "dtype"
    DIMENSIONS = "dimensions"
    STANDARD_NAME = "standard_name"
    UNITS = "units"
    FILL_VALUE = "_FillValue"
    COORDINATES = "coordinates"
    AXIS = "axis"
    FLAG_VALUES = "flag_values"
    FLAG_MEANINGS = "flag_meanings"
    EXTRA_ATTRS = "extra_attrs"

    ROLE_ATTR_SPECS: dict[str, tuple[str, ...]] = {
        "data": ("standard_name", "units", "_FillValue", "coordinates"),
        "coordinate": ("standard_name", "units", "axis"),
    }

    _FILL_ATTR_RE = re.compile(r"^_*fill_?value_*$|^_*missing_?value_*$", re.IGNORECASE)

    def __init__(
        self,
        netcdf_path: str,
        portal_global_attrs: tuple[str, ...] | None = None,
    ):
        self.netcdf_path = netcdf_path
        if portal_global_attrs is not None:
            self.portal_global_attrs = tuple(portal_global_attrs)
        self.ds = self.read_netcdf()
        try:
            self.metadata_dict = self.create_metadata_dict()
        finally:
            if self.ds is not None:
                try:
                    self.ds.close()
                except Exception:
                    pass

    def create_metadata_dict(self) -> dict[str, Any]:
        return {
            "global_attributes": self.read_global_attrs(),
            "dimensions": self.read_dimensions(),
            "variables": self.read_variables(),
        }

    def read_netcdf(self):
        try:
            ds = xr.open_dataset(self.netcdf_path, decode_times=False, decode_cf=False)
            log.info("NetCDF loaded successfully!")
            return ds
        except FileNotFoundError:
            log.error(f"Error: The file at '{self.netcdf_path}' could not be found. Check the path.")
        except Exception as e:
            log.error(f"An error occurred while trying to open the file: {e}")
        return None

    def normalize_global_attrs(self, global_info: dict[str, Any]) -> dict[str, Any]:
        """Hook for subclasses to normalize domain-specific global attributes."""
        return global_info

    def read_global_attrs(self) -> dict[str, Any] | None:
        first_class_attrs = list(dict.fromkeys(
            (*self.portal_global_attrs, *self.UNIVERSAL_GLOBAL_ATTRS)
        ))
        try:
            raw_global_attrs = dict(self.ds.attrs)
            global_info: dict[str, Any] = {}
            for attr_name in first_class_attrs:
                if attr_name in raw_global_attrs:
                    global_info[attr_name] = raw_global_attrs.pop(attr_name)

            global_info = self.normalize_global_attrs(global_info)
            global_info[self.EXTRA_GLOBAL_ATTRS] = raw_global_attrs
            return global_info
        except Exception as e:
            log.error(f"An unexpected error occurred while reading netcdf global attributes: {e}")
            return None

    def read_dimensions(self) -> list[dict[str, Any]] | None:
        try:
            with nc.Dataset(self.netcdf_path) as src:
                return [
                    {
                        self.NAME: name,
                        self.SIZE: len(dim),
                        self.UNLIMITED: dim.isunlimited(),
                    }
                    for name, dim in src.dimensions.items()
                ]
        except Exception as e:
            log.error(f"An unexpected error occurred while reading netcdf dimensions: {e}")
            return None

    @staticmethod
    def _extract_coordinate_bounds(var: xr.DataArray) -> dict | None:
        """Return {'min': float, 'max': float} for a numeric coordinate variable, masking fill values."""
        if var.size == 0 or var.size > 1_000_000:
            return None
        if not np.issubdtype(var.dtype, np.number) or np.issubdtype(var.dtype, np.bool_):
            return None
        try:
            arr = np.asarray(var.values, dtype=np.float64)
        except (TypeError, ValueError):
            return None

        mask = np.isfinite(arr)
        for fill_key in ("_FillValue", "missing_value"):
            if fill_key in var.attrs:
                try:
                    fv = float(var.attrs[fill_key])
                    if np.isfinite(fv):
                        mask &= ~np.isclose(arr, fv, rtol=1e-6, atol=1e-6)
                except (TypeError, ValueError):
                    pass

        valid = arr[mask]
        if valid.size == 0:
            return None
        return {"min": float(np.min(valid)), "max": float(np.max(valid))}

    def infer_variable_type(self, name: str, var: xr.DataArray) -> str:
        """Classify a non-coordinate variable role. Subclasses may override."""
        return self.DATA

    def extract_observed_values(self, name: str, var_type: str, var: xr.DataArray) -> Any:
        """Extract observed flag or code values for validation. Subclasses may extend."""
        if "flag_values" in var.attrs or "flag_meanings" in var.attrs:
            return self._extract_unique_flag_values(var)
        return None

    def postprocess_variables(self, variables: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Second-pass hook for cross-variable role classification."""
        return variables

    def read_variables(self) -> list[dict[str, Any]]:
        variables: list[dict[str, Any]] = []

        try:
            for name, var in self.ds.coords.items():
                raw_attrs = {k: _normalize_nc_var_attr(v) for k, v in var.attrs.items()}
                attribute_dict, required_fields = self.peel_out_required_var_attrs(
                    raw_attrs, var_type=self.COORDINATE
                )
                var_info = {
                    self.NAME: name,
                    self.VAR_TYPE: self.COORDINATE,
                    self.DTYPE: str(var.dtype),
                    self.DIMENSIONS: list(var.dims),
                    self.EXTRA_ATTRS: attribute_dict,
                } | required_fields
                bounds = self._extract_coordinate_bounds(var)
                if bounds is not None:
                    var_info[self.OBSERVED_VALUES] = bounds
                variables.append(var_info)
        except Exception as e:
            log.error(f"An unexpected error occurred while reading netcdf coordinate variables: {e}")

        try:
            for name, var in self.ds.data_vars.items():
                var_type = self.infer_variable_type(name, var) or self.DATA
                raw_attrs = {k: _normalize_nc_var_attr(v) for k, v in var.attrs.items()}
                attribute_dict, required_fields = self.peel_out_required_var_attrs(
                    raw_attrs, var_type=var_type
                )
                var_info = {
                    self.NAME: name,
                    self.VAR_TYPE: var_type,
                    self.DTYPE: str(var.dtype),
                    self.DIMENSIONS: list(var.dims),
                    self.EXTRA_ATTRS: attribute_dict,
                } | required_fields

                observed = self.extract_observed_values(name, var_type, var)
                if observed is not None:
                    var_info[self.OBSERVED_VALUES] = observed

                variables.append(var_info)
        except Exception as e:
            log.error(f"An unexpected error occurred while reading netcdf data variables: {e}")

        return self.postprocess_variables(variables)

    def peel_out_required_var_attrs(
        self, attribute_dict: dict, var_type: str
    ) -> tuple[dict, dict]:
        required_dict: dict[str, Any] = {}
        spec = self.ROLE_ATTR_SPECS.get(var_type)
        if spec is None:
            spec = self.ROLE_ATTR_SPECS[self.DATA]

        for attr_name in spec:
            if attr_name == self.FILL_VALUE:
                fill_val = _pop_fill_value_alias(attribute_dict)
                if fill_val is not None:
                    required_dict[self.FILL_VALUE] = fill_val
            elif attr_name == self.FLAG_VALUES:
                if "flag_values" in attribute_dict:
                    required_dict[self.FLAG_VALUES] = self._format_flag_values(
                        attribute_dict.pop("flag_values")
                    )
            elif attr_name in attribute_dict:
                required_dict[attr_name] = attribute_dict.pop(attr_name)

        return attribute_dict, required_dict

    @staticmethod
    def _format_flag_values(value) -> str:
        if hasattr(value, "tolist"):
            value = value.tolist()
        values = value if isinstance(value, (list, tuple)) else [value]
        return ", ".join(
            item.decode() if isinstance(item, bytes) else str(item)
            for item in values
        )

    @classmethod
    def _extract_unique_flag_values(cls, var) -> list:
        """Return sorted unique non-fill values from an xarray DataArray (decode_cf=False)."""
        data = np.asarray(var.values).ravel()

        for key, raw_fill in var.attrs.items():
            if not cls._FILL_ATTR_RE.match(str(key)) or raw_fill is None or not data.size:
                continue
            fill_vals = raw_fill.tolist() if hasattr(raw_fill, "tolist") else raw_fill
            if not isinstance(fill_vals, (list, tuple)):
                fill_vals = [fill_vals]
            for fv in fill_vals:
                if (
                    np.issubdtype(data.dtype, np.floating)
                    and isinstance(fv, (float, np.floating))
                    and np.isnan(fv)
                ):
                    data = data[~np.isnan(data)]
                else:
                    data = data[data != fv]

        if np.issubdtype(data.dtype, np.floating) and data.size:
            data = data[~np.isnan(data)]

        if data.size == 0:
            return []

        result = []
        for val in np.unique(data):
            if isinstance(val, (bytes, np.bytes_)):
                decoded = val.decode("utf-8", errors="replace").strip("\x00 ")
                if decoded:
                    result.append(decoded)
            elif isinstance(val, np.integer):
                result.append(int(val))
            elif isinstance(val, np.floating):
                result.append(int(val) if val.is_integer() else float(val))
            else:
                result.append(str(val))
        return result

    @classmethod
    def _extract_unique_string_values(cls, var) -> list[str]:
        """Return unique non-empty, non-fill strings from a char ('S1') or string DataArray."""
        raw = np.asarray(var.values)
        if raw.size == 0:
            return []

        if raw.dtype.kind == "S" and raw.dtype.itemsize == 1 and raw.ndim >= 1:
            raw = nc.chartostring(raw)

        fill_strings = set()
        for key, raw_fill in var.attrs.items():
            if cls._FILL_ATTR_RE.match(str(key)) and raw_fill is not None:
                fv = (
                    raw_fill.decode("utf-8", errors="replace")
                    if isinstance(raw_fill, (bytes, np.bytes_))
                    else str(raw_fill)
                )
                fill_strings.add(fv.replace("\x00", "").strip())

        seen = set()
        values = []
        for item in np.atleast_1d(raw).ravel().tolist():
            if isinstance(item, (bytes, np.bytes_)):
                item = item.decode("utf-8", errors="replace")
            if not isinstance(item, str):
                continue
            cleaned = item.replace("\x00", "").strip()
            if cleaned and cleaned not in fill_strings and cleaned not in seen:
                seen.add(cleaned)
                values.append(cleaned)
        return values


# ===================================================================
# Relational NetCDF Load / Save / Sanitize / Clone Helpers
# ===================================================================

def _format_value_for_ui(value):
    """Converts lists/arrays/NaNs into safe types for Dash text inputs."""
    if isinstance(value, (list, tuple)):
        return ", ".join(map(str, value))
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return value


def _nan_fill_to_str(raw_val) -> Optional[str]:
    if (
        isinstance(raw_val, np.ndarray)
        and raw_val.ndim <= 1
        and raw_val.size == 1
        and np.issubdtype(raw_val.dtype, np.floating)
    ):
        raw_val = raw_val.reshape(())[()]
    if isinstance(raw_val, np.floating) and np.isnan(raw_val):
        return "NaNf" if isinstance(raw_val, (np.float16, np.float32)) else "NaN"
    if isinstance(raw_val, float) and math.isnan(raw_val):
        return "NaN"
    return None


def _sanitize_for_json(value):
    """Recursively converts numpy scalars/arrays and bytes into JSONB-safe Python primitives."""
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, np.ndarray):
        return [_sanitize_for_json(x) for x in value.tolist()]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and _FILL_OR_MISSING_KEY_RE.match(k.strip()):
                nan_str = _nan_fill_to_str(v)
                if nan_str is not None:
                    out[k] = nan_str
                    continue
            out[k] = _sanitize_for_json(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize_for_json(v) for v in value]
    if isinstance(value, str) and value.strip() == "":
        return None
    return value


def _enum_value(maybe_enum):
    if maybe_enum is None:
        return None
    return maybe_enum.value if hasattr(maybe_enum, "value") else maybe_enum


def _iso_or_none(dt):
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _strip_invalid_enum_fields(
    kwargs: dict, enum_field_map: dict, record_label: str, issues: list
) -> None:
    for field_name, enum_cls in (enum_field_map or {}).items():
        if field_name not in kwargs:
            continue
        raw_value = kwargs[field_name]
        if raw_value is None:
            continue
        matched = _coerce_enum(raw_value, enum_cls)
        if matched is None:
            valid_options = [e.value for e in enum_cls]
            log.warning(
                "Invalid %s value %r on %s (valid options: %s). Leaving field unset",
                field_name, raw_value, record_label, valid_options,
            )
            issues.append({
                "record": record_label,
                "field": field_name,
                "invalid_value": raw_value,
                "valid_options": valid_options,
            })
            kwargs.pop(field_name)
        else:
            kwargs[field_name] = _enum_value(matched)


def save_netcdf_metadata(
    session,
    submission_id: str,
    netcdf_metadata_dict: dict,
    *,
    is_new_upload: bool = False,
    filename: Optional[str] = None,
    prior_filename: Optional[str] = None,
    refresh_baseline: bool = False,
    portal_global_attr_fields: tuple[str, ...] = (),
    global_enum_fields: Optional[dict] = None,
    variable_enum_fields: Optional[dict] = None,
) -> list:
    """
    Persists parsed or edited NetCDF metadata across `netcdf_global_attributes`,
    `netcdf_dimension`, and `netcdf_variable`. Portal-declared first-class global
    attributes are stored in `portal_global_attrs` JSONB.
    """
    issues: list[dict] = []
    netcdf_metadata_dict = _sanitize_for_json(netcdf_metadata_dict)

    oads_metadata_id = get_or_create_oads_metadata_id(
        session=session, submission_id=submission_id
    )

    stmt = (
        select(NetcdfGlobalAttributes.og_netcdf_metadata)
        .where(NetcdfGlobalAttributes.oads_metadata_id == oads_metadata_id)
    )
    existing_og_metadata = session.execute(stmt).scalar_one_or_none()

    if is_new_upload:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        current_snapshot = copy.deepcopy(netcdf_metadata_dict)
        if filename:
            current_snapshot["_filename"] = filename

        prev_fn = (
            existing_og_metadata.get("_filename")
            if isinstance(existing_og_metadata, dict)
            else None
        ) or prior_filename

        if refresh_baseline:
            initial_snapshot = copy.deepcopy(current_snapshot)
        elif isinstance(existing_og_metadata, dict) and existing_og_metadata.get("_initial_netcdf_metadata"):
            initial_snapshot = copy.deepcopy(existing_og_metadata["_initial_netcdf_metadata"])
            if not initial_snapshot.get("_filename") and prev_fn:
                initial_snapshot["_filename"] = prev_fn
        elif isinstance(existing_og_metadata, dict):
            initial_snapshot = {
                k: copy.deepcopy(v)
                for k, v in existing_og_metadata.items()
                if k not in ("_initial_netcdf_metadata", "_file_history")
            }
            if not initial_snapshot.get("_filename") and prev_fn:
                initial_snapshot["_filename"] = prev_fn
        else:
            initial_snapshot = copy.deepcopy(current_snapshot)

        history = list((existing_og_metadata or {}).get("_file_history") or [])
        if not history and isinstance(existing_og_metadata, dict) and prev_fn and prev_fn != filename:
            history.append({"version": 1, "filename": prev_fn, "uploaded_at": None})
        elif (
            history
            and initial_snapshot.get("_filename")
            and history[0].get("filename") != initial_snapshot.get("_filename")
        ):
            history.insert(0, {
                "version": 1,
                "filename": initial_snapshot["_filename"],
                "uploaded_at": None,
            })
            for idx, entry in enumerate(history, 1):
                entry["version"] = idx

        if filename:
            history.append({
                "version": len(history) + 1,
                "filename": filename,
                "uploaded_at": now_iso,
            })

        og_metadata_to_store = {
            **current_snapshot,
            "_initial_netcdf_metadata": initial_snapshot,
            "_file_history": history,
        }
    elif existing_og_metadata is not None:
        og_metadata_to_store = existing_og_metadata
    else:
        og_metadata_to_store = copy.deepcopy(netcdf_metadata_dict)

    try:
        session.query(NetcdfGlobalAttributes).filter_by(
            oads_metadata_id=oads_metadata_id
        ).delete(synchronize_session=False)
        session.query(NetcdfDimension).filter_by(
            oads_metadata_id=oads_metadata_id
        ).delete(synchronize_session=False)
        session.query(NetcdfVariable).filter_by(
            oads_metadata_id=oads_metadata_id
        ).delete(synchronize_session=False)

        global_attrs = dict(netcdf_metadata_dict.get(GLOBAL_ATTRIBUTES) or {})
        _strip_invalid_enum_fields(
            global_attrs, global_enum_fields or {}, GLOBAL_ATTRIBUTES, issues
        )

        universal_kwargs = {
            col: global_attrs.pop(col)
            for col in UNIVERSAL_GLOBAL_ATTR_FIELDS
            if col in global_attrs
        }
        extra_global_attrs = global_attrs.pop("extra_global_attrs", None)

        reserved = {"id", "oads_metadata_id", "og_netcdf_metadata", "portal_global_attrs"}
        portal_attrs = {}
        for key in portal_global_attr_fields:
            if key in global_attrs and global_attrs[key] is not None:
                portal_attrs[key] = _enum_value(global_attrs.pop(key))
            else:
                global_attrs.pop(key, None)
        for key, val in list(global_attrs.items()):
            if key not in reserved and not key.startswith("_") and val is not None:
                portal_attrs[key] = _enum_value(val)

        session.add(
            NetcdfGlobalAttributes(
                oads_metadata_id=oads_metadata_id,
                portal_global_attrs=portal_attrs,
                extra_global_attrs=extra_global_attrs,
                og_netcdf_metadata=og_metadata_to_store,
                **universal_kwargs,
            )
        )

        for item in netcdf_metadata_dict.get(DIMENSIONS) or []:
            dim_kwargs = {
                k: item[k] for k in ("name", "size", "unlimited") if k in item
            }
            session.add(NetcdfDimension(oads_metadata_id=oads_metadata_id, **dim_kwargs))

        for item in netcdf_metadata_dict.get(VARIABLES) or []:
            var_kwargs = dict(item)
            dims = var_kwargs.get("dimensions")
            if isinstance(dims, (list, tuple)):
                var_kwargs["dimensions"] = " ".join(str(d) for d in dims)

            record_label = f"variable:{var_kwargs.get('name', 'unknown')}"
            _strip_invalid_enum_fields(
                var_kwargs, variable_enum_fields or {}, record_label, issues
            )
            if "var_type" in var_kwargs and var_kwargs["var_type"] is not None:
                var_kwargs["var_type"] = str(_enum_value(var_kwargs["var_type"]))

            for field_name in VARIABLE_STRING_FIELDS:
                if field_name in var_kwargs and var_kwargs[field_name] is not None:
                    var_kwargs[field_name] = str(var_kwargs[field_name])

            clean_var_kwargs = {
                k: v for k, v in var_kwargs.items() if k in VARIABLE_COLUMN_NAMES
            }
            session.add(NetcdfVariable(oads_metadata_id=oads_metadata_id, **clean_var_kwargs))

        session.commit()
    except Exception:
        session.rollback()
        log.exception("Failed to save NetCDF metadata: rolled back.")
        raise

    log.info(f"NetCDF metadata saved (oads_metadata_id={oads_metadata_id})")
    return issues


def _global_attrs_row_to_dict(
    row: Optional[NetcdfGlobalAttributes],
    portal_global_attr_fields: tuple[str, ...] = (),
) -> dict:
    if row is None:
        info = {k: None for k in portal_global_attr_fields}
        for k in UNIVERSAL_GLOBAL_ATTR_FIELDS:
            info[k] = "" if k in NUMERIC_GLOBAL_FIELDS else None
        info["extra_global_attrs"] = {}
        return info

    portal_attrs = dict(row.portal_global_attrs or {})
    info = {}
    for field_name in portal_global_attr_fields:
        info[field_name] = _enum_value(portal_attrs.pop(field_name, None))
    for field_name, val in portal_attrs.items():
        info[field_name] = _enum_value(val)

    for field_name in UNIVERSAL_GLOBAL_ATTR_FIELDS:
        value = getattr(row, field_name)
        if field_name in ("time_coverage_start", "time_coverage_end"):
            info[field_name] = _iso_or_none(value)
        elif field_name in NUMERIC_GLOBAL_FIELDS:
            info[field_name] = str(value) if value is not None else ""
        else:
            info[field_name] = value

    info["extra_global_attrs"] = row.extra_global_attrs or {}
    return info


def _dimension_row_to_dict(row: NetcdfDimension) -> dict:
    return {
        "name": row.name,
        "size": row.size,
        "unlimited": row.unlimited,
    }


def _variable_row_to_dict(
    row: NetcdfVariable,
    infer_variable_type: Optional[Callable[[str], Optional[str]]] = None,
) -> dict:
    var_dict = {}
    for field_name in VARIABLE_FIELDS:
        value = getattr(row, field_name)
        if field_name == "var_type":
            var_type = _enum_value(value)
            if var_type == "data" and infer_variable_type is not None:
                var_type = infer_variable_type(row.name) or var_type
            var_dict[field_name] = var_type
        elif field_name == "dimensions":
            var_dict[field_name] = value.split(" ") if value else []
        elif field_name == "extra_attrs":
            var_dict[field_name] = value or {}
        else:
            var_dict[field_name] = value
    return var_dict


def load_netcdf_metadata(
    session,
    submission_id: str,
    *,
    portal_global_attr_fields: tuple[str, ...] = (),
    infer_variable_type: Optional[Callable[[str], Optional[str]]] = None,
) -> Optional[dict]:
    oads_metadata_id = get_oads_metadata_id(session, submission_id)
    if oads_metadata_id is None:
        return None

    global_attrs_row = session.execute(
        select(NetcdfGlobalAttributes).where(
            NetcdfGlobalAttributes.oads_metadata_id == oads_metadata_id
        )
    ).scalar_one_or_none()

    dimension_rows = session.execute(
        select(NetcdfDimension)
        .where(NetcdfDimension.oads_metadata_id == oads_metadata_id)
        .order_by(NetcdfDimension.id)
    ).scalars().all()

    variable_rows = session.execute(
        select(NetcdfVariable)
        .where(NetcdfVariable.oads_metadata_id == oads_metadata_id)
        .order_by(NetcdfVariable.id)
    ).scalars().all()

    if global_attrs_row is None and not dimension_rows and not variable_rows:
        return None

    return {
        GLOBAL_ATTRIBUTES: _global_attrs_row_to_dict(
            global_attrs_row, portal_global_attr_fields=portal_global_attr_fields
        ),
        DIMENSIONS: [_dimension_row_to_dict(d) for d in dimension_rows],
        VARIABLES: [
            _variable_row_to_dict(v, infer_variable_type=infer_variable_type)
            for v in variable_rows
        ],
    }


def load_original_netcdf_metadata(
    session,
    submission_id: str,
    *,
    infer_variable_type: Optional[Callable[[str], Optional[str]]] = None,
) -> Optional[dict]:
    oads_metadata_id = get_oads_metadata_id(session, submission_id)
    if oads_metadata_id is None:
        return None

    stmt = (
        select(NetcdfGlobalAttributes.og_netcdf_metadata)
        .where(NetcdfGlobalAttributes.oads_metadata_id == oads_metadata_id)
    )
    og_dict = session.execute(stmt).scalar_one_or_none()
    if not og_dict:
        return og_dict

    def _normalize_snapshot_vars(snapshot: dict) -> None:
        for var in snapshot.get("variables") or []:
            if var.get("var_type") == "data" and infer_variable_type is not None:
                var["var_type"] = infer_variable_type(var.get("name")) or var["var_type"]
            for field_name in VARIABLE_STRING_FIELDS:
                if field_name in var and var[field_name] is not None:
                    var[field_name] = str(var[field_name])

    _normalize_snapshot_vars(og_dict)
    if isinstance(og_dict.get("_initial_netcdf_metadata"), dict):
        _normalize_snapshot_vars(og_dict["_initial_netcdf_metadata"])
    return og_dict


def clone_netcdf_metadata(session, original_oads_metadata, clone_oads_metadata) -> None:
    """Deep-clones NetCDF global attributes, dimensions, and variables onto a cloned OadsMetadata row."""
    orig_ga = session.execute(
        select(NetcdfGlobalAttributes).where(
            NetcdfGlobalAttributes.oads_metadata_id == original_oads_metadata.id
        )
    ).scalar_one_or_none()

    if orig_ga is not None:
        ga_cols = {
            c.name: copy.deepcopy(getattr(orig_ga, c.name))
            for c in NetcdfGlobalAttributes.__table__.columns
            if c.name not in ("id", "oads_metadata_id")
        }
        session.add(NetcdfGlobalAttributes(oads_metadata_id=clone_oads_metadata.id, **ga_cols))

    orig_dims = session.execute(
        select(NetcdfDimension)
        .where(NetcdfDimension.oads_metadata_id == original_oads_metadata.id)
        .order_by(NetcdfDimension.id)
    ).scalars().all()
    for d in orig_dims:
        session.add(
            NetcdfDimension(
                oads_metadata_id=clone_oads_metadata.id,
                name=d.name,
                size=d.size,
                unlimited=d.unlimited,
            )
        )

    orig_vars = session.execute(
        select(NetcdfVariable)
        .where(NetcdfVariable.oads_metadata_id == original_oads_metadata.id)
        .order_by(NetcdfVariable.id)
    ).scalars().all()
    for v in orig_vars:
        v_cols = {
            c.name: copy.deepcopy(getattr(v, c.name))
            for c in NetcdfVariable.__table__.columns
            if c.name not in ("id", "oads_metadata_id")
        }
        session.add(NetcdfVariable(oads_metadata_id=clone_oads_metadata.id, **v_cols))