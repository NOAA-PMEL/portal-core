from __future__ import annotations

import copy
import os
import time
import uuid
from typing import Any

from dash import ALL, MATCH, Input, Output, Patch, State, ctx, html, no_update
from dash.exceptions import PreventUpdate
from sqlalchemy import select
from sqlalchemy.orm import Session

from portal_core.constants import (
    _OVERLAY_HIDDEN,
    _PANEL_CLOSED,
    UPLOAD_DIRECTORY,
    postgres_engine,
)
from portal_core.engine import NetcdfPortalEngine
from portal_core.layouts import (
    _dimension_strip,
    _err_text,
    _extra_attr_row,
    _extra_attr_row_children,
    _imported_var_card,
    _var_card_body_children,
    _var_err_pill_style,
    _var_warn_pill_style,
    build_ledger_children,
    diff_badge_children,
    diff_badge_style,
    merge_variable_roles,
)
from portal_core.layouts.modal_header import build_modal_filename_badge
from portal_core.models import NetcdfGlobalAttributes, Submission
from portal_core.utils import (
    app_logger as log,
    get_data_files,
    get_oads_metadata_id,
    get_submissions_with_file_lists,
    update_submission_validation_counts,
)
from portal_core.utils.auth_utils import (
    AuthenticationError,
    SubmissionAccessError,
    get_or_create_current_user,
    require_submission_access,
)
from portal_core.utils.carryover import (
    extract_prior_portal_edits,
    filter_matching_edits,
)
from portal_core.utils.file_display_utils import build_banner
from portal_core.utils.metadata_diff import (
    _coerce_enum,
    summarize_diff_counts,
)
from portal_core.utils.netcdf_parser import (
    _format_value_for_ui,
    _sanitize_for_json,
)

GLOBAL = "global"
VARIABLE = "variable"
ERROR = "error"
WARNING = "warning"

_SCOPE_BY_TAB = {
    "about_this_file": GLOBAL,
    "data_variables": VARIABLE,
}

_COUNT_STYLE = {
    "fontSize": "9.5px",
    "fontWeight": "700",
    "padding": "1px 6px",
    "borderRadius": "8px",
    "lineHeight": "1.5",
    "color": "#ff4d4d",
    "backgroundColor": "#2a1215",
    "border": "1px solid rgba(255, 77, 77, 0.4)",
}

_WARNING_COUNT_STYLE = {
    **_COUNT_STYLE,
    "color": "#f7b44f",
    "backgroundColor": "rgba(247, 180, 79, .1)",
    "border": "1px solid rgba(247, 180, 79, .45)",
}


# ---------------------------------------------------------------------------
# Reusable Problem-Grouping Helpers
# ---------------------------------------------------------------------------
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


def error_count_by_variable(problems: list) -> dict:
    """{var_name: n} -- drives the error count pill on a collapsed variable card."""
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


def variable_problems_by_name(problems: list) -> dict:
    """{var_name: {field_name: [problem, ...]}} -- keyed to match nc-vars-store names."""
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


def _visible_problems(problems, mode, submission_id):
    """Quiet/loud filter helper for missing-attribute problems."""
    loud = bool(submission_id) and (mode or {}).get("loud_for") == submission_id
    if loud:
        return problems or []
    return [p for p in (problems or []) if p["kind"] != "missing"]


# ---------------------------------------------------------------------------
# Form-State Builders & Persistence Helpers
# ---------------------------------------------------------------------------
def build_global_attributes_dict_from_fields(
    global_field_ids: list[dict],
    global_field_values: list[Any],
    extra_attr_key_ids: list[dict],
    extra_attr_key_values: list[Any],
    extra_attr_value_ids: list[dict],
    extra_attr_value_values: list[Any],
    extra_attrs_store: list[dict] | None = None,
) -> dict[str, Any]:
    """Assemble global_attributes dict from pattern-matched `nc-global-field` inputs + extra rows."""
    removed_uids = {e["uid"] for e in (extra_attrs_store or []) if e.get("removed")}

    extra_keys_map = {k["index"]: v for k, v in zip(extra_attr_key_ids or [], extra_attr_key_values or [])}
    extra_values_map = {k["index"]: v for k, v in zip(extra_attr_value_ids or [], extra_attr_value_values or [])}
    live_extra_global_attrs = {}
    for uid, k in extra_keys_map.items():
        if uid in removed_uids:
            continue
        v = extra_values_map.get(uid)
        if k and k.strip():
            live_extra_global_attrs[k.strip()] = v

    out: dict[str, Any] = {}
    for fid, val in zip(global_field_ids or [], global_field_values or []):
        if isinstance(fid, dict) and fid.get("field"):
            out[fid["field"]] = val
    out["extra_global_attrs"] = live_extra_global_attrs
    return out


def build_variables_list(
    vars_store,
    standard_name_ids,
    standard_name_values,
    long_name_ids,
    long_name_values,
    units_ids,
    units_values,
    fill_value_ids,
    fill_value_values,
    coordinate_ids,
    coordinate_values,
    axis_ids,
    axis_values,
    flag_values_ids,
    flag_values_values,
    flag_meanings_ids,
    flag_meanings_values,
    var_extra_attr_key_ids,
    var_extra_attr_key_values,
    var_extra_attr_value_ids,
    var_extra_attr_value_values,
    var_extra_stores=None,
    variable_roles: dict[str, dict[str, Any]] | None = None,
):
    """Assemble variables list from mounted/unmounted variable card inputs + role definitions."""
    def _by_uids(ids, values):
        return {id_["index"]: val for id_, val in zip(ids or [], values or [])}

    live_maps = {
        "standard_name": _by_uids(standard_name_ids, standard_name_values),
        "long_name": _by_uids(long_name_ids, long_name_values),
        "units": _by_uids(units_ids, units_values),
        "_FillValue": _by_uids(fill_value_ids, fill_value_values),
        "coordinates": _by_uids(coordinate_ids, coordinate_values),
        "axis": _by_uids(axis_ids, axis_values),
        "flag_values": _by_uids(flag_values_ids, flag_values_values),
        "flag_meanings": _by_uids(flag_meanings_ids, flag_meanings_values),
    }

    roles = merge_variable_roles(variable_roles)

    store_by_uid = {}
    removed_by_var = {}
    for entry in (var_extra_stores or []):
        var_uid = entry["id"]["index"]
        raw_data = entry.get("data")
        if raw_data is None:
            continue
        store_by_uid[var_uid] = raw_data
        removed_by_var[var_uid] = {e["uid"] for e in raw_data if e.get("removed")}

    mounted_extra_var_uids = {k_id["index"] for k_id in (var_extra_attr_key_ids or [])}

    extra_var_attrs_map: dict[str, dict[str, Any]] = {}
    for k_id, k_val, v_val in zip(
        var_extra_attr_key_ids or [],
        var_extra_attr_key_values or [],
        var_extra_attr_value_values or [],
    ):
        var_uid = k_id["index"]
        attr_uid = k_id["attr_uid"]
        if attr_uid in removed_by_var.get(var_uid, set()):
            continue
        key_text = (k_val or "").strip()
        if not key_text:
            continue
        extra_var_attrs_map.setdefault(var_uid, {})[key_text] = v_val

    mounted = set()
    for ids in (
        standard_name_ids,
        long_name_ids,
        units_ids,
        fill_value_ids,
        coordinate_ids,
        axis_ids,
        flag_values_ids,
        flag_meanings_ids,
    ):
        mounted.update(id_["index"] for id_ in (ids or []))

    variables = []
    for var in (vars_store or []):
        uid = var.get("uid")
        var_type = var.get("var_type")
        attrs = var.get("attributes") or {}

        def live_or_stored(field: str):
            fmap = live_maps.get(field, {})
            return fmap[uid] if uid in fmap else attrs.get(field)

        if uid in mounted and uid in mounted_extra_var_uids:
            extra = extra_var_attrs_map.get(uid, {})
        elif uid in store_by_uid:
            store_entries = store_by_uid[uid]
            extra = {
                (e.get("key") or "").strip(): e.get("value")
                for e in store_entries
                if not e.get("removed") and (e.get("key") or "").strip()
            }
        else:
            extra = dict(attrs.get("extra_attrs") or {})

        variable_dict = {
            "name": var.get("name"),
            "var_type": var_type,
            "dtype": var.get("dtype"),
            "dimensions": var.get("dimensions") or [],
            "extra_attrs": extra,
            "observed_values": var.get("observed_values"),
        }

        role_cfg = roles.get(var_type)
        if role_cfg:
            persisted = role_cfg.get("persisted_fields")
            if persisted is None:
                persisted = tuple(s["field"] for s in role_cfg.get("fields", ()))
            for field_name in persisted:
                variable_dict[field_name] = live_or_stored(field_name)

        variables.append(variable_dict)

    return variables


def _check_submission_ownership(submission_id: str, *, require_editable: bool = False) -> None:
    """Resolve current user from session and verify submission ownership."""
    with Session(postgres_engine) as session:
        user = get_or_create_current_user(session)
        require_submission_access(
            session, submission_id, user, require_editable=require_editable
        )


def _persist_and_refresh_validation_counts(
    submission_id: str,
    problems: list[dict],
) -> list[dict]:
    """Persist error/warning counts for a submission and return refreshed grid rows."""
    error_count = sum(1 for p in problems if p.get("severity") == "error")
    warning_count = sum(1 for p in problems if p.get("severity") == "warning")
    update_submission_validation_counts(submission_id, error_count, warning_count)

    with Session(postgres_engine) as session:
        sub = session.get(Submission, submission_id)
        if sub is None:
            return no_update
        dashboard_user_id = sub.dashboard_user_id

    df = get_submissions_with_file_lists(dashboard_user_id, "")
    if not df.empty:
        df = df.sort_values(by="date_created", ascending=False)
    return df.to_dict("records")


def _active_global_extra_keys(
    extra_attr_key_ids, extra_attr_key_values, extra_attrs_store
) -> list[str]:
    """Return live key strings for non-removed global extra-attribute rows."""
    removed_uids = {
        row.get("uid")
        for row in (extra_attrs_store or [])
        if isinstance(row, dict) and row.get("removed")
    }
    return [
        val
        for id_obj, val in zip(extra_attr_key_ids or [], extra_attr_key_values or [])
        if isinstance(id_obj, dict) and id_obj.get("index") not in removed_uids
    ]


# ---------------------------------------------------------------------------
# Dash Callback Registration
# ---------------------------------------------------------------------------
def register_netcdf_metadata_callbacks(app, portal) -> None:
    if not isinstance(portal, NetcdfPortalEngine):
        return

    variable_roles = portal.get_variable_roles()
    dropdown_global_fields = {
        spec["field"]
        for spec in (portal.global_attribute_fields or ())
        if spec.get("kind") == "dropdown"
    }
    extra_section_fields = set(getattr(portal, "extra_section_fields", None) or ())

    # Build role label & grouping lookups dynamically from `portal.get_variable_roles()`
    filter_accent = "#4f8ef7"
    var_type_labels = {"all": "total"}
    var_group_order: list[tuple[str, str]] = []
    if "coordinate" in variable_roles:
        var_group_order.append(("coordinate", "Coordinate Variables"))
    for role_key, cfg in variable_roles.items():
        lbl = cfg.get("label", role_key)
        var_type_labels[role_key] = lbl if lbl.isupper() else role_key
        if role_key != "coordinate":
            heading_prefix = "Coordinate" if role_key == "coordinate" else lbl
            var_group_order.append((role_key, f"{heading_prefix} Variables"))

    visible_var_fields = {
        spec["field"]
        for cfg in variable_roles.values()
        for spec in cfg.get("fields", ())
    }

    # =======================================================================
    # 1. Global Attributes Tab Callbacks
    # =======================================================================
    @app.callback(
        Output("nc-extra-attrs-container", "children"),
        Output("nc-extra-attrs-store", "data"),
        Input("btn-add-nc-extra-attr", "n_clicks"),
        State("nc-extra-attrs-store", "data"),
        prevent_initial_call=True,
    )
    def add_extra_global_attribute(add_clicks, store):
        if not add_clicks:
            raise PreventUpdate
        new_uid = str(uuid.uuid4())
        new_entry = {"uid": new_uid, "key": "", "value": "", "is_original": False, "removed": False}
        new_row = _extra_attr_row(uid=new_uid, key="", value="", is_original=False, removed=False)
        if not store:
            return [new_row], [new_entry]
        children_patch = Patch()
        children_patch.append(new_row)
        store_patch = Patch()
        store_patch.append(new_entry)
        return children_patch, store_patch

    @app.callback(
        Output({"type": "nc-extra-attr-row", "index": MATCH}, "children"),
        Output({"type": "nc-extra-attr-row", "index": MATCH}, "style"),
        Input({"type": "btn-action-nc-extra-attr", "index": MATCH}, "n_clicks"),
        State({"type": "btn-action-nc-extra-attr", "index": MATCH}, "children"),
        State({"type": "nc-extra-attr-key", "index": MATCH}, "value"),
        State({"type": "nc-extra-attr-value", "index": MATCH}, "value"),
        State({"type": "nc-extra-attr-row", "index": MATCH}, "style"),
        State("nc-extra-attrs-store", "data"),
        prevent_initial_call=True,
    )
    def toggle_global_attribute_row_ui(n_clicks, current_btn_label, key, value, row_style, store):
        if not n_clicks:
            raise PreventUpdate

        uid = ctx.triggered_id["index"]
        entry = next((e for e in (store or []) if e["uid"] == uid), None)
        is_original = entry.get("is_original", False) if entry else False

        if not is_original:
            return [], {**(row_style or {}), "display": "none"}

        new_removed = current_btn_label == "Remove"

        row_container_style = {
            "backgroundColor": "#1c1c1c" if new_removed else "#252525",
            "border": "1px solid #333" if new_removed else "1px solid #2a2a2a",
            "borderRadius": "6px",
            "padding": "8px 12px",
            "display": "flex",
            "alignItems": "center",
            "gap": "10px",
            "marginBottom": "6px",
            "opacity": "0.55" if new_removed else "1",
        }

        return _extra_attr_row_children(
            uid=uid,
            key=key,
            value=value,
            var_uid=None,
            removed=new_removed,
            is_original=True,
        ), row_container_style

    @app.callback(
        Output("nc-extra-attrs-store", "data", allow_duplicate=True),
        Input({"type": "btn-action-nc-extra-attr", "index": ALL}, "n_clicks"),
        State({"type": "btn-action-nc-extra-attr", "index": ALL}, "id"),
        State({"type": "btn-action-nc-extra-attr", "index": ALL}, "children"),
        State("nc-extra-attrs-store", "data"),
        prevent_initial_call=True,
    )
    def sync_global_attribute_store_toggle(n_clicks_list, id_list, label_list, store):
        if not ctx.triggered_id:
            raise PreventUpdate

        target_uid = ctx.triggered_id["index"]
        clicked_index = next(i for i, identity in enumerate(id_list) if identity["index"] == target_uid)
        action_label = label_list[clicked_index]

        store = store or []
        entry = next((e for e in store if e["uid"] == target_uid), None)
        if entry is None:
            raise PreventUpdate

        if not entry.get("is_original", "False"):
            return [e for e in store if e["uid"] != target_uid]

        new_removed = action_label == "Undo"
        return [
            {**e, "removed": new_removed} if e["uid"] == target_uid else e
            for e in store
        ]

    @app.callback(
        Output("nc-extra-attrs-container", "children", allow_duplicate=True),
        Output("nc-extra-attrs-store", "data", allow_duplicate=True),
        Output({"type": "nc-global-field", "field": ALL}, "value"),
        Output("nc-var-cards-container", "children"),
        Output("nc-vars-store", "data"),
        Output("nc-var-count", "children"),
        Output("nc-dimension-strip", "children"),
        Output("metadata-problems-store", "data", allow_duplicate=True),
        Output("metadata-diff-store", "data", allow_duplicate=True),
        Output("metadata-ready-store", "data"),
        Output("open-metadata-store", "data", allow_duplicate=True),
        Output("nc-var-group-store", "data", allow_duplicate=True),
        Output("nc-var-group-btn", "style", allow_duplicate=True),
        Input("metadata-load-signal-store", "data"),
        State("current-submission", "data"),
        State("original-parsed-data-store", "data"),
        State("metadata-modal-overlay", "style"),
        prevent_initial_call="initial_duplicate",
    )
    def load_and_render_metadata_from_db(metadata_store, submission_id, original_store, modal_style):
        log.debug(
            "[load_and_render_metadata_from_db]: triggered=%s, sub=%s, meta_sub=%s",
            ctx.triggered_id,
            submission_id,
            (metadata_store or {}).get("_submission_id"),
        )

        if (
            isinstance(metadata_store, dict)
            and metadata_store.get("_submission_id")
            and submission_id
            and metadata_store.get("_submission_id") != submission_id
        ):
            raise PreventUpdate

        original_store = (
            metadata_store.get("_original_dict")
            if isinstance(metadata_store, dict) and "_original_dict" in metadata_store
            else original_store
        )

        is_closed = (modal_style or {}).get("display") in (None, "none")
        should_open_now = (
            is_closed
            and isinstance(metadata_store, dict)
            and bool(metadata_store.get("_open_modal"))
        )
        ready_signal = {"ts": time.time()} if should_open_now else no_update
        next_open_store = None if should_open_now else no_update

        mounted_global_fields = [m["id"]["field"] for m in ctx.outputs_list[2]]

        default_group_btn_style = {
            "borderRadius": "3px",
            "fontSize": "10px",
            "fontWeight": "600",
            "padding": "4px 8px",
            "cursor": "pointer",
            "textTransform": "uppercase",
            "letterSpacing": ".04em",
            "whiteSpace": "nowrap",
            "fontFamily": "inherit",
            "background": "transparent",
            "border": "1px solid #2d2d2d",
            "color": "#999",
        }

        if not metadata_store or (
            not metadata_store.get("global_attributes") and not metadata_store.get("variables")
        ):
            empty_msg = [
                html.P(
                    "No additional attributes found.",
                    id="nc-extra-attrs-empty-msg",
                    style={
                        "color": "#555",
                        "fontStyle": "italic",
                        "fontSize": "12px",
                        "marginBottom": "8px",
                    },
                )
            ]
            empty_global_values = [
                None if (f in dropdown_global_fields or f in portal.global_attr_enum_fields) else ""
                for f in mounted_global_fields
            ]
            return (
                empty_msg,
                [],
                empty_global_values,
                [],
                [],
                "0 variables",
                [],
                [],
                None,
                ready_signal,
                next_open_store,
                False,
                default_group_btn_style,
            )

        required_global_attrs = metadata_store.get("global_attributes", {})
        normalized_global = dict(required_global_attrs)
        for field, enum_cls in portal.global_attr_enum_fields.items():
            coerced = _coerce_enum(normalized_global.get(field), enum_cls)
            normalized_global[field] = coerced.value if coerced is not None else None
        normalized_meta = {**metadata_store, "global_attributes": normalized_global}

        sub_id = metadata_store.get("_submission_id")
        effective_original = metadata_store.get("_original_dict")
        if not isinstance(effective_original, dict) or (
            effective_original.get("_submission_id") not in (None, sub_id)
        ):
            effective_original = (
                original_store
                if isinstance(original_store, dict)
                and original_store.get("_submission_id") in (None, sub_id)
                else None
            )

        problems = portal.validate_metadata(
            normalized_meta,
            effective_original,
            filename=metadata_store.get("_filename"),
        )
        for p in problems:
            p["_submission_id"] = sub_id
        diff = portal.build_diff(effective_original, normalized_meta) if effective_original else None

        extra_problem_map = global_extra_problems_by_field(problems)

        original_extra_global = (
            (effective_original or {}).get("global_attributes", {}).get("extra_global_attrs", {}) or {}
        )

        extra_attrs_store = []
        extra_global_attrs = required_global_attrs.get("extra_global_attrs", {}) or {}
        for key, value in extra_global_attrs.items():
            extra_attrs_store.append({
                "uid": str(uuid.uuid4()),
                "key": key,
                "value": _format_value_for_ui(value),
                "is_original": key in original_extra_global,
                "removed": False,
            })
        for key, value in original_extra_global.items():
            if key not in extra_global_attrs:
                extra_attrs_store.append({
                    "uid": str(uuid.uuid4()),
                    "key": key,
                    "value": _format_value_for_ui(value),
                    "is_original": True,
                    "removed": True,
                })

        extra_global_attrs_children = []
        for entry in extra_attrs_store:
            fp = extra_problem_map.get(entry["key"]) or {}
            extra_global_attrs_children.append(
                _extra_attr_row(
                    uid=entry["uid"],
                    key=entry["key"],
                    value=entry["value"],
                    is_original=entry["is_original"],
                    removed=entry["removed"],
                    key_problem=fp.get("key"),
                    value_problem=fp.get("value"),
                )
            )

        global_field_values = []
        for field_name in mounted_global_fields:
            if field_name in portal.global_attr_enum_fields or field_name in dropdown_global_fields:
                global_field_values.append(normalized_global.get(field_name))
            else:
                raw_val = required_global_attrs.get(field_name, "")
                global_field_values.append("" if raw_val is None else raw_val)

        original_vars_by_name = {
            v.get("name"): v for v in (original_store or {}).get("variables", [])
        }
        vars_store = []
        for var in metadata_store.get("variables", []):
            raw_dims = var.get("dimensions", [])
            flat_dims = " ".join(raw_dims) if isinstance(raw_dims, (list, tuple)) else str(raw_dims or "")
            vars_store.append({
                "uid": str(uuid.uuid4()),
                "name": var.get("name", ""),
                "var_type": var.get("var_type", ""),
                "dtype": var.get("dtype", ""),
                "dimensions": flat_dims,
                "attributes": var,
                "observed_values": var.get("observed_values"),
            })

        vars_children = []
        for var in vars_store:
            orig_var = original_vars_by_name.get(var["name"], {})
            vars_children.append(
                _imported_var_card(
                    uid=var.get("uid"),
                    name=var.get("name"),
                    var_type=var.get("var_type"),
                    dtype=var.get("dtype"),
                    dimensions=var.get("dimensions"),
                    attributes=var.get("attributes"),
                    original_extra_attrs=orig_var.get("extra_attrs", {}),
                    variable_roles=variable_roles,
                )
            )

        dimensions = metadata_store.get("dimensions", [])
        dimensions_children = [_dimension_strip(dimensions)]

        return (
            extra_global_attrs_children,
            extra_attrs_store,
            global_field_values,
            vars_children,
            vars_store,
            f"{len(vars_store)} variables",
            dimensions_children,
            problems,
            diff,
            ready_signal,
            next_open_store,
            False,
            default_group_btn_style,
        )

    @app.callback(
        Output({"type": "nc-field-dot", "field": ALL}, "style"),
        Output({"type": "nc-field-dot", "field": ALL}, "children"),
        Input("metadata-diff-store", "data"),
        prevent_initial_call=True,
    )
    def update_field_badges(diff):
        if not diff:
            raise PreventUpdate

        changed_by_field = {
            e["field"]: e for e in diff.get("global_attributes", {}).get("changed", [])
        }
        field_keys = [match["id"]["field"] for match in ctx.outputs_list[0]]

        styles, children = [], []
        for field in field_keys:
            entry = changed_by_field.get(field)
            if entry:
                was = entry["original"] if entry["original"] not in (None, "") else "(empty)"
                styles.append(diff_badge_style("changed"))
                children.append(diff_badge_children("changed", f"was {was}"))
            else:
                styles.append({"display": "none"})
                children.append([])

        return styles, children

    @app.callback(
        Output({"type": "nc-extra-attr-dot", "index": ALL}, "style"),
        Output({"type": "nc-extra-attr-dot", "index": ALL}, "children"),
        Input({"type": "nc-extra-attr-key", "index": ALL}, "value"),
        Input("metadata-diff-store", "data"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "id"),
        prevent_initial_call=True,
    )
    def update_extra_attr_badges(key_values, diff, key_ids):
        if not diff:
            raise PreventUpdate

        ga = diff.get("global_attributes", {})
        added = {
            e["field"].split(".", 1)[1]
            for e in ga.get("added", [])
            if e["field"].startswith("extra_global_attrs.")
        }
        changed = {
            e["field"].split(".", 1)[1]: e
            for e in ga.get("changed", [])
            if e["field"].startswith("extra_global_attrs.")
        }

        dot_indices = [match["id"]["index"] for match in ctx.outputs_list[0]]
        key_by_uid = {
            k_id["index"]: (k_val or "").strip() for k_id, k_val in zip(key_ids, key_values)
        }

        styles, children = [], []
        for uid in dot_indices:
            key = key_by_uid.get(uid, "")
            if key in added:
                styles.append(diff_badge_style("added"))
                children.append(diff_badge_children("added", "new attribute"))
            elif key in changed:
                was = changed[key]["original"] if changed[key]["original"] not in (None, "") else "(empty)"
                styles.append(diff_badge_style("changed"))
                children.append(diff_badge_children("changed", f"was: {was}"))
            else:
                styles.append({"display": "none"})
                children.append([])

        return styles, children

    @app.callback(
        Output({"type": "nc-field-err", "field": ALL}, "children"),
        Output({"type": "nc-field-wrap", "field": ALL}, "className"),
        Input("metadata-problems-store", "data"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def update_global_field_errors(problems, submission_id):
        problems = [
            p for p in (problems or []) if p.get("_submission_id") in (None, submission_id)
        ]
        by_field = global_problems_by_field(problems)

        err_fields = [m["id"]["field"] for m in ctx.outputs_list[0]]
        wrap_fields = [m["id"]["field"] for m in ctx.outputs_list[1]]

        direct_by_field: dict[str, list[dict]] = {}
        for p in problems:
            if p["scope"] == GLOBAL and p.get("field_part") is None:
                bucket = direct_by_field.setdefault(p["field"], [])
                bucket.append(p)
                bucket.sort(key=lambda item: 0 if item["severity"] == "error" else 1)

        children = [
            [
                _err_text(p["message"], p["severity"], p.get("link_text"), p.get("link_url"))
                for p in direct_by_field.get(f, [])
            ]
            for f in err_fields
        ]
        classes = [
            f"nc-field-wrap is-{by_field[f]['severity']}" if by_field.get(f) else "nc-field-wrap"
            for f in wrap_fields
        ]
        return children, classes

    @app.callback(
        Output({"type": "nc-extra-attr-key-err", "index": ALL}, "children"),
        Output({"type": "nc-extra-attr-key", "index": ALL}, "className"),
        Output({"type": "nc-extra-attr-err", "index": ALL}, "children"),
        Output({"type": "nc-extra-attr-value", "index": ALL}, "className"),
        Input("metadata-problems-store", "data"),
        Input({"type": "nc-extra-attr-key", "index": ALL}, "value"),
        Input("nc-extra-attrs-store", "data"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "id"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def update_extra_attr_field_errors(
        problems, extra_attr_key_values, extra_attrs_store, extra_attr_key_ids, submission_id
    ):
        if not extra_attr_key_ids or problems is None:
            raise PreventUpdate

        problems = [
            p for p in problems if p.get("_submission_id") in (None, submission_id)
        ]
        removed_uids = {e["uid"] for e in (extra_attrs_store or []) if e.get("removed")}

        extra_attr_keys = {
            id_["index"]: None if id_["index"] in removed_uids else (value or "").strip()
            for id_, value in zip(extra_attr_key_ids, extra_attr_key_values or [])
        }
        extra_attr_problems = global_extra_problems_by_field(problems)

        key_err_ids = [m["id"] for m in ctx.outputs_list[0]]
        key_cls_ids = [m["id"] for m in ctx.outputs_list[1]]
        val_err_ids = [m["id"] for m in ctx.outputs_list[2]]
        val_cls_ids = [m["id"] for m in ctx.outputs_list[3]]

        extra_attr_key_errors = []
        for id_ in key_err_ids:
            field = extra_attr_keys.get(id_["index"])
            p = (extra_attr_problems.get(field) or {}).get("key") if field else None
            extra_attr_key_errors.append(
                _err_text(p["message"], p["severity"]) if p and p["field"] == field else []
            )

        extra_attr_key_classes = []
        for id_ in key_cls_ids:
            field = extra_attr_keys.get(id_["index"])
            p = (extra_attr_problems.get(field) or {}).get("key") if field else None
            extra_attr_key_classes.append(
                f"nc-extra-attr-key is-{p['severity']}" if p else "nc-extra-attr-key"
            )

        extra_attr_errors = []
        for id_ in val_err_ids:
            field = extra_attr_keys.get(id_["index"])
            p = (extra_attr_problems.get(field) or {}).get("value") if field else None
            extra_attr_errors.append(
                _err_text(p["message"], p["severity"], p.get("link_text"), p.get("link_url"))
                if p and p["field"] == field
                else []
            )

        extra_attr_value_classes = []
        for id_ in val_cls_ids:
            field = extra_attr_keys.get(id_["index"])
            p = (extra_attr_problems.get(field) or {}).get("value") if field else None
            extra_attr_value_classes.append(
                f"nc-extra-attr-value is-{p['severity']}" if p else "nc-extra-attr-value"
            )

        return (
            extra_attr_key_errors,
            extra_attr_key_classes,
            extra_attr_errors,
            extra_attr_value_classes,
        )

    # =======================================================================
    # 2. Variables Tab Callbacks
    # =======================================================================
    @app.callback(
        Output({"type": "nc-var-card-body", "index": MATCH}, "style"),
        Output({"type": "nc-var-card-body", "index": MATCH}, "children"),
        Output({"type": "nc-var-arrow", "index": MATCH}, "children"),
        Input({"type": "nc-var-card-header", "index": MATCH}, "n_clicks"),
        State({"type": "nc-var-card-body", "index": MATCH}, "style"),
        State({"type": "nc-var-card-body", "index": MATCH}, "children"),
        State({"type": "nc-var-extra-store", "index": MATCH}, "data"),
        State("nc-vars-store", "data"),
        prevent_initial_call=True,
    )
    def toggle_var_card(n_clicks, current_style, body_children, extra_store, vars_store):
        uid = ctx.triggered_id["index"]
        if current_style.get("display") == "none":
            if not body_children:
                entry = next((v for v in (vars_store or []) if v.get("uid") == uid), None)
                if entry is None:
                    raise PreventUpdate
                children = _var_card_body_children(
                    uid=uid,
                    var_type=entry.get("var_type"),
                    attributes=entry.get("attributes") or {},
                    extra_store_data=extra_store or [],
                    variable_roles=variable_roles,
                )
            else:
                children = no_update
            return {**current_style, "display": "block"}, children, "▾"
        return {**current_style, "display": "none"}, no_update, "▸"

    @app.callback(
        Output({"type": "nc-var-extra-container", "index": MATCH}, "children"),
        Output({"type": "nc-var-extra-store", "index": MATCH}, "data"),
        Input({"type": "btn-add-nc-var-attr", "index": MATCH}, "n_clicks"),
        State({"type": "nc-var-extra-store", "index": MATCH}, "data"),
        prevent_initial_call=True,
    )
    def add_var_extra_attr(n_clicks, store):
        if not n_clicks:
            raise PreventUpdate
        var_uid = ctx.triggered_id["index"]
        new_uid = str(uuid.uuid4())
        new_entry = {"uid": new_uid, "key": "", "value": "", "is_original": False, "removed": False}
        new_row = _extra_attr_row(
            uid=new_uid, key="", value="", var_uid=var_uid, is_original=False, removed=False
        )
        if not store:
            return [new_row], [new_entry]
        children_patch = Patch()
        children_patch.append(new_row)
        store_patch = Patch()
        store_patch.append(new_entry)
        return children_patch, store_patch

    @app.callback(
        Output({"type": "nc-var-extra-attr-row", "index": MATCH, "attr_uid": MATCH}, "children"),
        Output({"type": "nc-var-extra-attr-row", "index": MATCH, "attr_uid": MATCH}, "style"),
        Input({"type": "btn-action-nc-var-extra-attr", "index": MATCH, "attr_uid": MATCH}, "n_clicks"),
        State({"type": "btn-action-nc-var-extra-attr", "index": MATCH, "attr_uid": MATCH}, "children"),
        State({"type": "nc-var-extra-attr-key", "index": MATCH, "attr_uid": MATCH}, "value"),
        State({"type": "nc-var-extra-attr-value", "index": MATCH, "attr_uid": MATCH}, "value"),
        State({"type": "nc-var-extra-attr-row", "index": MATCH, "attr_uid": MATCH}, "style"),
        State({"type": "nc-var-extra-store", "index": MATCH}, "data"),
        prevent_initial_call=True,
    )
    def toggle_var_extra_attr_row_ui(n_clicks, current_btn_label, key, value, row_style, store):
        if not n_clicks:
            raise PreventUpdate

        var_uid = ctx.triggered_id["index"]
        attr_uid = ctx.triggered_id["attr_uid"]

        entry = next((e for e in (store or []) if e["uid"] == attr_uid), None)
        is_original = entry.get("is_original", "False") if entry else False

        if not is_original:
            return [], {**(row_style or {}), "display": "none"}

        new_removed = current_btn_label == "Remove"
        row_container_style = {
            "backgroundColor": "#1c1c1c" if new_removed else "#252525",
            "border": "1px solid #333" if new_removed else "1px solid #2a2a2a",
            "borderRadius": "6px",
            "padding": "8px 12px",
            "display": "flex",
            "alignItems": "center",
            "gap": "10px",
            "marginBottom": "6px",
            "opacity": "0.55" if new_removed else "1",
        }
        return _extra_attr_row_children(
            uid=attr_uid,
            key=key,
            value=value,
            var_uid=var_uid,
            removed=new_removed,
            is_original=True,
        ), row_container_style

    @app.callback(
        Output({"type": "nc-var-extra-store", "index": ALL}, "data", allow_duplicate=True),
        Input({"type": "btn-action-nc-var-extra-attr", "index": ALL, "attr_uid": ALL}, "n_clicks"),
        State({"type": "btn-action-nc-var-extra-attr", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "btn-action-nc-var-extra-attr", "index": ALL, "attr_uid": ALL}, "children"),
        State({"type": "nc-var-extra-store", "index": ALL}, "id"),
        State({"type": "nc-var-extra-store", "index": ALL}, "data"),
        prevent_initial_call=True,
    )
    def sync_var_extra_store_toggle(n_clicks_list, id_list, label_list, store_ids, store_datas):
        if not ctx.triggered_id:
            raise PreventUpdate

        target_var_uid = ctx.triggered_id["index"]
        target_attr_uid = ctx.triggered_id["attr_uid"]

        clicked_idx = next(
            i
            for i, identity in enumerate(id_list)
            if identity["index"] == target_var_uid and identity["attr_uid"] == target_attr_uid
        )
        action_label = label_list[clicked_idx]
        new_removed = action_label == "Undo"

        updated_outputs = []
        for s_id, s_data in zip(store_ids, store_datas):
            if s_id["index"] != target_var_uid:
                updated_outputs.append(no_update)
                continue

            current_data = s_data or []
            entry = next((e for e in current_data if e["uid"] == target_attr_uid), None)
            if entry is None:
                updated_outputs.append(no_update)
            elif not entry.get("is_original", False):
                updated_outputs.append([e for e in current_data if e["uid"] != target_attr_uid])
            else:
                updated_outputs.append([
                    {**e, "removed": new_removed} if e["uid"] == target_attr_uid else e
                    for e in current_data
                ])
        return updated_outputs

    @app.callback(
        Output("nc-var-filter-store", "data"),
        Input({"type": "nc-var-filter-btn", "index": ALL}, "n_clicks"),
        Input("current-submission", "data"),
        prevent_initial_call=True,
    )
    def update_filter_store(n_clicks, current_submission):
        trigger = ctx.triggered_id
        if trigger == "current-submission":
            return "all"
        if not any(n for n in n_clicks if n):
            return no_update
        return trigger["index"]

    @app.callback(
        Output({"type": "nc-var-filter-btn", "index": ALL}, "style"),
        Input("nc-var-filter-store", "data"),
        prevent_initial_call=False,
    )
    def update_filter_btn_styles(active_filter):
        current_filter = active_filter if active_filter is not None else "all"
        indices = [match["id"]["index"] for match in ctx.outputs_list]

        base_style = {
            "borderRadius": "3px",
            "fontSize": "10px",
            "fontWeight": "600",
            "padding": "4px 8px",
            "cursor": "pointer",
            "textTransform": "uppercase",
            "letterSpacing": ".04em",
            "fontFamily": "inherit",
        }
        inactive_style = {
            **base_style,
            "background": "transparent",
            "border": "1px solid #2d2d2d",
            "color": "#3a3a3a",
        }
        active_style = {
            **base_style,
            "background": f"{filter_accent}14",
            "border": f"1px solid {filter_accent}40",
            "color": filter_accent,
        }
        return [active_style if index == current_filter else inactive_style for index in indices]

    @app.callback(
        Output("nc-var-group-store", "data"),
        Output("nc-var-group-btn", "style"),
        Output("nc-var-cards-container", "children", allow_duplicate=True),
        Input("nc-var-group-btn", "n_clicks"),
        State("nc-var-group-store", "data"),
        State("nc-vars-store", "data"),
        State("nc-var-cards-container", "children"),
        prevent_initial_call=True,
    )
    def toggle_var_grouping(n_clicks, is_grouped, store, current_children):
        if not n_clicks or not store or not current_children:
            raise PreventUpdate

        def _extract_cards(nodes):
            found = {}
            for node in (nodes or []):
                if not isinstance(node, dict):
                    continue
                props = node.get("props") or {}
                node_id = props.get("id")
                if isinstance(node_id, dict) and node_id.get("type") == "nc-var-card":
                    found[node_id["index"]] = node
                elif "children" in props:
                    nested = props["children"]
                    found.update(_extract_cards(nested if isinstance(nested, list) else [nested]))
            return found

        cards_by_uid = _extract_cards(current_children)
        store_uids = {v.get("uid") for v in store if v.get("uid")}
        if not cards_by_uid or set(cards_by_uid.keys()) != store_uids:
            raise PreventUpdate

        next_grouped = not bool(is_grouped)
        base_style = {
            "borderRadius": "3px",
            "fontSize": "10px",
            "fontWeight": "600",
            "padding": "4px 8px",
            "cursor": "pointer",
            "textTransform": "uppercase",
            "letterSpacing": ".04em",
            "whiteSpace": "nowrap",
            "fontFamily": "inherit",
        }
        btn_style = (
            {
                **base_style,
                "background": "rgba(79,142,247,.08)",
                "border": "1px solid rgba(79,142,247,.25)",
                "color": "#4f8ef7",
            }
            if next_grouped
            else {
                **base_style,
                "background": "transparent",
                "border": "1px solid #2d2d2d",
                "color": "#999",
            }
        )

        if not next_grouped:
            next_children = [cards_by_uid[v["uid"]] for v in store if v.get("uid") in cards_by_uid]
            return next_grouped, btn_style, next_children

        grouped_children = []
        seen_types = set()
        for vtype, heading in var_group_order:
            seen_types.add(vtype)
            group_cards = [
                cards_by_uid[v["uid"]]
                for v in store
                if v.get("var_type") == vtype and v.get("uid") in cards_by_uid
            ]
            if not group_cards:
                continue
            grouped_children.append(
                html.Div(
                    id={"type": "nc-var-group-section", "index": vtype},
                    style={"marginBottom": "14px"},
                    children=[
                        html.Div(
                            f"{heading} ({len(group_cards)})",
                            style={
                                "fontSize": "11px",
                                "fontWeight": "600",
                                "color": "#94a3b8",
                                "textTransform": "uppercase",
                                "letterSpacing": ".05em",
                                "padding": "4px 2px 6px 2px",
                                "marginBottom": "6px",
                                "borderBottom": "1px solid #2d2d2d",
                            },
                        ),
                        *group_cards,
                    ],
                )
            )

        other_cards = [
            cards_by_uid[v["uid"]]
            for v in store
            if v.get("var_type") not in seen_types and v.get("uid") in cards_by_uid
        ]
        grouped_children.extend(other_cards)
        return next_grouped, btn_style, grouped_children

    @app.callback(
        Output({"type": "nc-var-card", "index": ALL}, "style"),
        Output("nc-var-count", "children", allow_duplicate=True),
        Input("nc-var-filter-store", "data"),
        Input("nc-vars-store", "data"),
        Input("nc-var-search", "value"),
        Input("nc-var-group-store", "data"),
        prevent_initial_call=True,
    )
    def filter_var_cards(active_filter, store, search_query, is_grouped):
        current_filter = active_filter if active_filter else "all"
        label = var_type_labels.get(current_filter, current_filter)
        query = (search_query or "").strip().lower()

        if not store:
            return [], html.Span("0 total variables", style={"color": filter_accent})

        indices = [match["id"]["index"] for match in ctx.outputs_list[0]]
        store_map = {entry["uid"]: entry for entry in store}

        styles = []
        visible_count = 0
        for index in indices:
            entry = store_map.get(index, {})
            var_type = entry.get("var_type")
            name = entry.get("name") or ""
            visible = (current_filter == "all" or var_type == current_filter) and (
                not query or query in name.lower()
            )
            if visible:
                visible_count += 1
            styles.append({
                "backgroundColor": "#252525",
                "border": "1px solid #2a2a2a",
                "borderRadius": "6px",
                "marginBottom": "8px",
                "overflow": "hidden",
                "display": "block" if visible else "none",
            })

        var_word = "variable" if visible_count == 1 else "variables"
        return styles, html.Span(f"{visible_count} {label} {var_word}", style={"color": filter_accent})

    @app.callback(
        Output({"type": "nc-var-group-section", "index": ALL}, "style"),
        Input("nc-var-filter-store", "data"),
        Input("nc-var-search", "value"),
        Input("nc-var-group-store", "data"),
        State("nc-vars-store", "data"),
        prevent_initial_call=True,
    )
    def update_var_group_section_visibility(active_filter, search_query, is_grouped, store):
        section_types = [match["id"]["index"] for match in ctx.outputs_list]
        if not section_types:
            return []
        current_filter = active_filter if active_filter else "all"
        query = (search_query or "").strip().lower()
        visible_types = {
            entry.get("var_type")
            for entry in (store or [])
            if (current_filter == "all" or entry.get("var_type") == current_filter)
            and (not query or query in (entry.get("name") or "").lower())
        }
        return [
            {"marginBottom": "14px", "display": "block" if vtype in visible_types else "none"}
            for vtype in section_types
        ]

    @app.callback(
        Output({"type": "nc-var-field-dot", "index": ALL, "field": ALL}, "style"),
        Output({"type": "nc-var-field-dot", "index": ALL, "field": ALL}, "children"),
        Input("metadata-diff-store", "data"),
        State("nc-vars-store", "data"),
        prevent_initial_call=True,
    )
    def update_var_field_badges(diff, vars_store):
        if not diff:
            raise PreventUpdate
        name_by_uid = {v["uid"]: v.get("name") for v in (vars_store or [])}
        changed_by_var = {
            entry["name"]: {f["field"]: f for f in entry["fields"]["changed"]}
            for entry in diff.get("variables", {}).get("changed", [])
        }
        dot_ids = [match["id"] for match in ctx.outputs_list[0]]
        styles, children = [], []
        for id_ in dot_ids:
            name = name_by_uid.get(id_["index"])
            entry = changed_by_var.get(name, {}).get(id_["field"]) if name else None
            if entry:
                was = entry["original"] if entry["original"] not in (None, "") else "(empty)"
                styles.append(diff_badge_style("changed"))
                children.append(diff_badge_children("changed", f"was: {was}"))
            else:
                styles.append({"display": "none"})
                children.append([])
        return styles, children

    @app.callback(
        Output({"type": "nc-var-extra-attr-dot", "index": ALL, "attr_uid": ALL}, "style"),
        Output({"type": "nc-var-extra-attr-dot", "index": ALL, "attr_uid": ALL}, "children"),
        Input({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "value"),
        Input("metadata-diff-store", "data"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "id"),
        State("nc-vars-store", "data"),
        prevent_initial_call=True,
    )
    def update_var_extra_attr_badges(key_values, diff, key_ids, vars_store):
        if not diff:
            raise PreventUpdate

        name_by_uid = {v["uid"]: v.get("name") for v in (vars_store or [])}
        added_by_var, changed_by_var = {}, {}
        for entry in diff.get("variables", {}).get("changed", []):
            name = entry["name"]
            fields = entry["fields"]
            added_by_var[name] = {
                f["field"].split(".", 1)[1]
                for f in fields["added"]
                if f["field"].startswith("extra_attrs.")
            }
            changed_by_var[name] = {
                f["field"].split(".", 1)[1]: f
                for f in fields["changed"]
                if f["field"].startswith("extra_attrs.")
            }

        dot_ids = [match["id"] for match in ctx.outputs_list[0]]
        key_by_id = {
            (k_id["index"], k_id["attr_uid"]): (k_val or "").strip()
            for k_id, k_val in zip(key_ids, key_values)
        }

        styles, children = [], []
        for id_ in dot_ids:
            name = name_by_uid.get(id_["index"])
            key = key_by_id.get((id_["index"], id_["attr_uid"]), "")
            added = added_by_var.get(name, {})
            changed = changed_by_var.get(name, {})
            if key in added:
                styles.append(diff_badge_style("added"))
                children.append(diff_badge_children("added", "new attribute"))
            elif key in changed:
                was = changed[key]["original"] if changed[key]["original"] not in (None, "") else "(empty)"
                styles.append(diff_badge_style("changed"))
                children.append(diff_badge_children("changed", f"was: {was}"))
            else:
                styles.append({"display": "none"})
                children.append([])
        return styles, children

    @app.callback(
        Output({"type": "nc-var-err-count", "index": ALL}, "children"),
        Output({"type": "nc-var-err-count", "index": ALL}, "style"),
        Output({"type": "nc-var-warn-count", "index": ALL}, "children"),
        Output({"type": "nc-var-warn-count", "index": ALL}, "style"),
        Output({"type": "nc-var-card", "index": ALL}, "className"),
        Input("metadata-problems-store", "data"),
        Input("metadata-validation-mode", "data"),
        Input("current-submission", "data"),
        Input("nc-vars-store", "data"),
        prevent_initial_call=True,
    )
    def update_var_card_errors(problems, mode, submission_id, vars_store):
        problems = [
            p for p in (problems or []) if p.get("_submission_id") in (None, submission_id)
        ]
        error_counts = error_count_by_variable(problems)
        warning_counts = warning_count_by_variable(problems)
        name_by_uid = {v["uid"]: v.get("name") for v in (vars_store or [])}

        error_pill_uids = [m["id"]["index"] for m in ctx.outputs_list[0]]
        warning_pill_uids = [m["id"]["index"] for m in ctx.outputs_list[2]]
        card_uids = [m["id"]["index"] for m in ctx.outputs_list[4]]

        error_children, error_styles = [], []
        for uid in error_pill_uids:
            var_name = name_by_uid.get(uid)
            n = error_counts.get(var_name, 0) if var_name else 0
            if n:
                error_children.append(f"{n} error" if n == 1 else f"{n} errors")
                error_styles.append(_var_err_pill_style())
            else:
                error_children.append([])
                error_styles.append({"display": "none"})

        warning_children, warning_styles = [], []
        for uid in warning_pill_uids:
            var_name = name_by_uid.get(uid)
            n = warning_counts.get(var_name, 0) if var_name else 0
            if n:
                warning_children.append(f"{n} warning" if n == 1 else f"{n} warnings")
                warning_styles.append(_var_warn_pill_style())
            else:
                warning_children.append([])
                warning_styles.append({"display": "none"})

        classes = []
        for uid in card_uids:
            var_name = name_by_uid.get(uid)
            if var_name and error_counts.get(var_name, 0):
                classes.append("nc-var-card has-errors")
            elif var_name and warning_counts.get(var_name, 0):
                classes.append("nc-var-card has-warnings")
            else:
                classes.append("nc-var-card")

        return error_children, error_styles, warning_children, warning_styles, classes

    @app.callback(
        Output({"type": "nc-var-field-err", "index": ALL, "field": ALL}, "children"),
        Output({"type": "nc-var-field-wrap", "index": ALL, "field": ALL}, "className"),
        Output({"type": "nc-var-record-err", "index": ALL}, "children"),
        Output({"type": "nc-var-extra-attr-err", "index": ALL, "attr_uid": ALL}, "children"),
        Output({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "className"),
        Output({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "className"),
        Output({"type": "nc-var-extra-attr-key-err", "index": ALL, "attr_uid": ALL}, "children"),
        Output({"type": "nc-var-extra-section-err", "index": ALL}, "children"),
        Input("metadata-problems-store", "data"),
        Input("metadata-validation-mode", "data"),
        Input("current-submission", "data"),
        Input({"type": "nc-var-card-body", "index": ALL}, "style"),
        Input({"type": "nc-var-extra-store", "index": ALL}, "data"),
        State("nc-vars-store", "data"),
        State({"type": "nc-var-extra-store", "index": ALL}, "id"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "value"),
        State({"type": "nc-var-extra-section-err", "index": ALL}, "id"),
        prevent_initial_call=True,
    )
    def update_var_field_errors(
        problems,
        mode,
        submission_id,
        body_styles,
        var_extra_stores,
        vars_store,
        var_extra_store_ids,
        extra_attr_key_ids,
        extra_attr_key_values,
        extra_section_err_ids,
    ):
        problems = [
            p for p in (problems or []) if p.get("_submission_id") in (None, submission_id)
        ]
        by_name = variable_problems_by_name(problems)
        name_by_uid = {v["uid"]: v.get("name") for v in (vars_store or [])}
        removed_attr_uids = {
            entry["uid"]
            for store_list in (var_extra_stores or [])
            for entry in (store_list or [])
            if entry.get("removed")
        }
        removed_attr_keys_by_uid = {
            store_id["index"]: {
                (entry.get("key") or "").strip()
                for entry in (store_list or [])
                if entry.get("removed") and (entry.get("key") or "").strip()
            }
            for store_id, store_list in zip(var_extra_store_ids or [], var_extra_stores or [])
        }

        err_ids = [m["id"] for m in ctx.outputs_list[0]]
        wrap_ids = [m["id"] for m in ctx.outputs_list[1]]
        record_ids = [m["id"] for m in ctx.outputs_list[2]]
        extra_attr_err_ids = [m["id"] for m in ctx.outputs_list[3]]
        extra_attr_value_ids = [m["id"] for m in ctx.outputs_list[4]]
        extra_attr_key_out_ids = [m["id"] for m in ctx.outputs_list[5]]
        extra_attr_key_err_ids = [m["id"] for m in ctx.outputs_list[6]]
        extra_attr_keys = {
            (id_["index"], id_["attr_uid"]): (
                None if id_["attr_uid"] in removed_attr_uids else (value or "").strip()
            )
            for id_, value in zip(extra_attr_key_ids or [], extra_attr_key_values or [])
        }

        def _lookup(id_):
            return by_name.get(name_by_uid.get(id_["index"]), {}).get(id_["field"], [])

        children = [
            [
                _err_text(p["message"], p["severity"], p.get("link_text"), p.get("link_url"))
                for p in _lookup(id_)
                if p["field"] == id_["field"]
            ]
            for id_ in err_ids
        ]
        classes = [
            f"nc-field-wrap is-{probs[0]['severity']}" if (probs := _lookup(id_)) else "nc-field-wrap"
            for id_ in wrap_ids
        ]

        record_errors = []
        for id_ in record_ids:
            var_name = name_by_uid.get(id_["index"])
            field_problems = by_name.get(var_name, {})
            extra_fields = {
                field for (uid, _), field in extra_attr_keys.items() if uid == id_["index"]
            }
            record_errors.append([
                _err_text(
                    problem["message"],
                    problem["severity"],
                    problem.get("link_text"),
                    problem.get("link_url"),
                )
                for field, probs in field_problems.items()
                if field not in visible_var_fields
                and field not in extra_fields
                and field not in extra_section_fields
                for problem in probs
            ])

        extra_section_errors = []
        for id_ in extra_section_err_ids:
            var_name = name_by_uid.get(id_["index"])
            field_problems = by_name.get(var_name, {})
            extra_fields = {
                field for (uid, _), field in extra_attr_keys.items() if uid == id_["index"]
            }
            removed_for_var = removed_attr_keys_by_uid.get(id_["index"], set())
            extra_section_errors.append([
                _err_text(
                    problem["message"],
                    problem["severity"],
                    problem.get("link_text"),
                    problem.get("link_url"),
                )
                for field, probs in field_problems.items()
                if field in extra_section_fields
                and field not in extra_fields
                and field not in removed_for_var
                for problem in probs
            ])

        extra_attr_errors = []
        for id_ in extra_attr_err_ids:
            var_name = name_by_uid.get(id_["index"])
            field = extra_attr_keys.get((id_["index"], id_["attr_uid"]))
            probs = by_name.get(var_name, {}).get(field, [])
            value_problems = [p for p in probs if p.get("field_part") != "key"]
            extra_attr_errors.append([
                _err_text(
                    problem["message"],
                    problem["severity"],
                    problem.get("link_text"),
                    problem.get("link_url"),
                )
                for problem in value_problems
            ])

        extra_attr_value_classes = []
        for id_ in extra_attr_value_ids:
            var_name = name_by_uid.get(id_["index"])
            field = extra_attr_keys.get((id_["index"], id_["attr_uid"]))
            probs = by_name.get(var_name, {}).get(field, [])
            value_problems = [p for p in probs if p.get("field_part") != "key"]
            extra_attr_value_classes.append(
                f"nc-var-extra-attr-value is-{value_problems[0]['severity']}"
                if value_problems
                else "nc-var-extra-attr-value"
            )

        extra_attr_key_classes = []
        for id_ in extra_attr_key_out_ids:
            var_name = name_by_uid.get(id_["index"])
            field = extra_attr_keys.get((id_["index"], id_["attr_uid"]))
            probs = by_name.get(var_name, {}).get(field, [])
            key_problems = [p for p in probs if p.get("field_part") == "key"]
            extra_attr_key_classes.append(
                f"nc-var-extra-attr-key is-{key_problems[0]['severity']}"
                if key_problems
                else "nc-var-extra-attr-key"
            )

        extra_attr_key_errors = []
        for id_ in extra_attr_key_err_ids:
            var_name = name_by_uid.get(id_["index"])
            field = extra_attr_keys.get((id_["index"], id_["attr_uid"]))
            probs = by_name.get(var_name, {}).get(field, [])
            key_problems = [p for p in probs if p.get("field_part") == "key"]
            extra_attr_key_errors.append([
                _err_text(
                    problem["message"],
                    problem["severity"],
                    problem.get("link_text"),
                    problem.get("link_url"),
                )
                for problem in key_problems
            ])

        return (
            children,
            classes,
            record_errors,
            extra_attr_errors,
            extra_attr_value_classes,
            extra_attr_key_classes,
            extra_attr_key_errors,
            extra_section_errors,
        )

    # =======================================================================
    # 3. Upload Parse, DB Load, Save, Live Sync & Changes Ledger Callbacks
    # =======================================================================
    @app.callback(
        Output("parsed-data-store", "data"),
        Output("edited-parsed-data-store", "data"),
        Output("data-parse-status", "children"),
        Output("original-parsed-data-store", "data"),
        Output("metadata-load-signal-store", "data"),
        Output("submissions", "rowData", allow_duplicate=True),
        Output("pending-carryover-edits-store", "data", allow_duplicate=True),
        Input("newly-uploaded-data-file", "data"),
        State("current-submission", "data"),
        State("original-parsed-data-store", "data"),
        prevent_initial_call=True,
    )
    def parse_uploaded_netcdf(newly_uploaded_signal, state_current_submission, state_original_data):
        if not state_current_submission:
            raise PreventUpdate

        df_data = get_data_files(state_current_submission, "data")
        if not df_data.empty and "scan_status" in df_data.columns:
            df_data = df_data[df_data["scan_status"] == "clean"]

        if df_data.empty:
            return {}, {}, "", {}, {}, no_update, None

        latest_file = df_data.iloc[-1]
        filename = latest_file["filename"]

        if not str(filename).lower().endswith(".nc"):
            return (
                no_update,
                no_update,
                html.Div(
                    f"'{filename}' isn't a netCDF file - metadata fields won't auto-populate.",
                    style={"color": "#f7b44f", "fontSize": "12px", "marginTop": "8px", "fontWeight": "bold"},
                ),
                no_update,
                no_update,
                no_update,
                None,
            )

        file_path = os.path.join(UPLOAD_DIRECTORY, str(state_current_submission), filename)
        if not os.path.exists(file_path):
            raise PreventUpdate

        try:
            raw_meta = portal.parse_netcdf(file_path)
            metadata_dict = _sanitize_for_json(copy.deepcopy(raw_meta))
            for var in metadata_dict.get("variables", []):
                dims = var.get("dimensions")
                if isinstance(dims, (list, tuple)):
                    var["dimensions"] = " ".join(dims)
                if isinstance(var.get("extra_attrs"), dict) and "long_name" in var["extra_attrs"]:
                    var["long_name"] = var["extra_attrs"].pop("long_name")
        except Exception as e:
            return (
                no_update,
                no_update,
                html.Div(
                    f"Couldn't read metadata from {filename}: {str(e)}. "
                    f"You can still fill in metadata manually.",
                    style={"color": "#f76f6f", "fontSize": "12px", "marginTop": "8px"},
                ),
                no_update,
                no_update,
                no_update,
                no_update,
            )

        try:
            try:
                _check_submission_ownership(state_current_submission, require_editable=False)
            except (AuthenticationError, SubmissionAccessError, LookupError) as e:
                return (
                    no_update,
                    no_update,
                    html.Div(
                        str(e),
                        style={"color": "#f76f6f", "fontSize": "12px", "marginTop": "8px", "fontWeight": "bold"},
                    ),
                    no_update,
                    no_update,
                    no_update,
                    no_update,
                )

            pending_carryover = None
            with Session(postgres_engine) as session:
                prior_current = portal.load_metadata(session, state_current_submission)
                prior_og = portal.load_original_metadata(session, state_current_submission)
                if prior_current and prior_og:
                    prior_edits = extract_prior_portal_edits(prior_current, prior_og)
                    matched = filter_matching_edits(prior_edits, metadata_dict)
                    if matched.get("total_count", 0) > 0:
                        pending_carryover = {
                            "submission_id": state_current_submission,
                            "matched": matched,
                        }

                legacy_generated_fn = None
                if not (prior_og or {}).get("_filename"):
                    df_gen = get_data_files(state_current_submission, "generated")
                    if not df_gen.empty:
                        raw_gen = str(df_gen.iloc[0]["filename"])
                        candidate = os.path.basename(raw_gen)
                        if candidate and candidate != filename:
                            legacy_generated_fn = candidate

                prior_fn = (
                    (prior_og or {}).get("_filename")
                    or (
                        (state_original_data or {}).get("_filename")
                        if (state_original_data or {}).get("_submission_id") == state_current_submission
                        else None
                    )
                    or legacy_generated_fn
                )

                portal.save_metadata(
                    session=session,
                    submission_id=state_current_submission,
                    netcdf_metadata_dict=metadata_dict,
                    is_new_upload=True,
                    filename=filename,
                    prior_filename=prior_fn,
                )
                persisted_og = portal.load_original_metadata(
                    session=session,
                    submission_id=state_current_submission,
                )
        except Exception as e:
            return (
                no_update,
                no_update,
                html.Div(
                    f"Parsed {filename}, but saving the metadata failed: {str(e)}. "
                    f"Nothing was saved -- please try re-uploading. "
                    f"Please review metadata in step 3.",
                    style={"color": "#f76f6f", "fontSize": "12px", "marginTop": "8px", "fontWeight": "bold"},
                ),
                no_update,
                no_update,
                no_update,
                no_update,
            )

        metadata_dict["_submission_id"] = state_current_submission
        metadata_dict["_filename"] = filename

        original_store_payload = copy.deepcopy(persisted_og) if persisted_og else copy.deepcopy(metadata_dict)
        original_store_payload["_submission_id"] = state_current_submission
        original_store_payload["_filename"] = filename

        load_signal = {**metadata_dict, "_original_dict": original_store_payload}

        problems = portal.validate_metadata(
            metadata_dict,
            original_store_payload,
            filename=filename,
        )
        grid_rows = _persist_and_refresh_validation_counts(state_current_submission, problems)

        try:
            portal.enqueue_post_save_export(str(state_current_submission))
        except Exception:
            log.exception(
                "Failed to enqueue post-upload export for submission_id=%s",
                state_current_submission,
            )

        return (
            metadata_dict,
            metadata_dict,
            html.Div(
                f"✅ Successfully parsed metadata from {filename} "
                f"({len(metadata_dict.get('variables', []))} variables, "
                f"{len(metadata_dict.get('dimensions', []))} dimensions) "
                f"Please review metadata in step 3.",
                style={"color": "#38d9a9", "fontSize": "12px", "marginTop": "8px", "fontWeight": "bold"},
            ),
            original_store_payload,
            load_signal,
            grid_rows,
            pending_carryover,
        )

    @app.callback(
        Output("modal-filename-badge", "children"),
        Output("modal-filename-badge", "style"),
        Output("modal-filename-badge", "title"),
        Input("metadata-load-signal-store", "data"),
        Input("edited-parsed-data-store", "data"),
        Input("metadata-problems-store", "data"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def update_modal_filename_badge(load_signal, edited_data, problems, submission_id):
        filename = None
        for store in (edited_data, load_signal):
            if (
                isinstance(store, dict)
                and store.get("_submission_id") in (None, submission_id)
                and store.get("_filename")
            ):
                filename = store["_filename"]
                break

        scoped_problems = [
            p for p in (problems or []) if p.get("_submission_id") in (None, submission_id)
        ]
        return build_modal_filename_badge(filename, scoped_problems)

    @app.callback(
        Output("edited-parsed-data-store", "data", allow_duplicate=True),
        Output("original-parsed-data-store", "data", allow_duplicate=True),
        Output("metadata-load-signal-store", "data", allow_duplicate=True),
        Output("data-parse-status", "children", allow_duplicate=True),
        Output("metadata-save-status", "children", allow_duplicate=True),
        Input("current-submission", "data"),
        Input("open-metadata-store", "data"),
        prevent_initial_call=True,
    )
    def load_existing_netcdf_metadata(state_current_submission, open_metadata_store):
        log.info("Attempting to load netcdf metadata from DB....")
        if not state_current_submission:
            raise PreventUpdate

        triggered = set(ctx.triggered_prop_ids)
        should_open = "open-metadata-store.data" in triggered and open_metadata_store is not None

        if triggered == {"current-submission.data"} and open_metadata_store is not None:
            raise PreventUpdate

        try:
            _check_submission_ownership(state_current_submission, require_editable=False)
        except (AuthenticationError, SubmissionAccessError, LookupError):
            raise PreventUpdate

        with Session(postgres_engine) as session:
            metadata_dict = portal.load_metadata(
                session=session,
                submission_id=state_current_submission,
            )
            original_dict = portal.load_original_metadata(
                session=session,
                submission_id=state_current_submission,
            )

        df_data = get_data_files(state_current_submission, "data")
        filename = str(df_data.iloc[-1]["filename"]) if not df_data.empty else None

        if metadata_dict is None:
            load_signal = (
                {
                    "_open_modal": True,
                    "_filename": filename,
                    "_submission_id": state_current_submission,
                }
                if should_open
                else None
            )
            return {}, {}, load_signal, "", ""

        metadata_dict["_submission_id"] = state_current_submission
        metadata_dict["_filename"] = filename
        if original_dict is not None:
            original_dict["_submission_id"] = state_current_submission
            if not original_dict.get("_filename"):
                original_dict["_filename"] = filename

        load_signal = {
            **metadata_dict,
            "_open_modal": should_open,
            "_original_dict": original_dict,
            "_load_ts": time.time(),
        }
        return metadata_dict, original_dict, load_signal, "", ""

    @app.callback(
        Output("grid-notifications", "children", allow_duplicate=True),
        Output("metadata-save-status", "children"),
        Output("metadata-modal-overlay", "style", allow_duplicate=True),
        Output("wizard-panel", "style", allow_duplicate=True),
        Output("wizard-overlay", "style", allow_duplicate=True),
        Output("metadata-problems-store", "data", allow_duplicate=True),
        Output("metadata-validation-mode", "data", allow_duplicate=True),
        Output("submissions", "rowData", allow_duplicate=True),
        Input("btn-save-metadata", "n_clicks"),
        Input("btn-save-close-metadata", "n_clicks"),
        State("current-submission", "data"),
        State({"type": "nc-global-field", "field": ALL}, "id"),
        State({"type": "nc-global-field", "field": ALL}, "value"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "value"),
        State({"type": "nc-extra-attr-value", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-value", "index": ALL}, "value"),
        State("edited-parsed-data-store", "data"),
        State("nc-vars-store", "data"),
        State({"type": "nc-var-standard-name", "index": ALL}, "id"),
        State({"type": "nc-var-standard-name", "index": ALL}, "value"),
        State({"type": "nc-var-long-name", "index": ALL}, "id"),
        State({"type": "nc-var-long-name", "index": ALL}, "value"),
        State({"type": "nc-var-units", "index": ALL}, "id"),
        State({"type": "nc-var-units", "index": ALL}, "value"),
        State({"type": "nc-var-fill-value", "index": ALL}, "id"),
        State({"type": "nc-var-fill-value", "index": ALL}, "value"),
        State({"type": "nc-var-coordinates", "index": ALL}, "id"),
        State({"type": "nc-var-coordinates", "index": ALL}, "value"),
        State({"type": "nc-var-axis", "index": ALL}, "id"),
        State({"type": "nc-var-axis", "index": ALL}, "value"),
        State({"type": "nc-var-flag-values", "index": ALL}, "id"),
        State({"type": "nc-var-flag-values", "index": ALL}, "value"),
        State({"type": "nc-var-flag-meanings", "index": ALL}, "id"),
        State({"type": "nc-var-flag-meanings", "index": ALL}, "value"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "value"),
        State({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "value"),
        State("nc-extra-attrs-store", "data"),
        State({"type": "nc-var-extra-store", "index": ALL}, "id"),
        State({"type": "nc-var-extra-store", "index": ALL}, "data"),
        State("original-parsed-data-store", "data"),
        prevent_initial_call=True,
    )
    def save_metadata(
        n_clicks,
        n_clicks_close,
        submission_id,
        global_field_ids,
        global_field_values,
        extra_attr_key_ids,
        extra_attr_key_values,
        extra_attr_value_ids,
        extra_attr_value_values,
        edited_parsed_data,
        vars_store,
        standard_name_ids,
        standard_name_values,
        long_name_ids,
        long_name_values,
        units_ids,
        units_values,
        fill_value_ids,
        fill_value_values,
        coordinate_ids,
        coordinate_values,
        axis_ids,
        axis_values,
        flag_values_ids,
        flag_values_values,
        flag_meanings_ids,
        flag_meanings_values,
        var_extra_attr_key_ids,
        var_extra_attr_key_values,
        var_extra_attr_value_ids,
        var_extra_attr_value_values,
        extra_attrs_store,
        var_extra_store_ids,
        var_extra_store_data,
        original_parsed_data,
    ):
        if not submission_id:
            raise PreventUpdate

        var_extra_stores = [
            {"id": i, "data": d} for i, d in zip(var_extra_store_ids, var_extra_store_data)
        ]

        global_attributes = build_global_attributes_dict_from_fields(
            global_field_ids=global_field_ids,
            global_field_values=global_field_values,
            extra_attr_key_ids=extra_attr_key_ids,
            extra_attr_key_values=extra_attr_key_values,
            extra_attr_value_ids=extra_attr_value_ids,
            extra_attr_value_values=extra_attr_value_values,
            extra_attrs_store=extra_attrs_store,
        )

        variables = build_variables_list(
            vars_store=vars_store,
            standard_name_ids=standard_name_ids,
            standard_name_values=standard_name_values,
            long_name_ids=long_name_ids,
            long_name_values=long_name_values,
            units_ids=units_ids,
            units_values=units_values,
            fill_value_ids=fill_value_ids,
            fill_value_values=fill_value_values,
            coordinate_ids=coordinate_ids,
            coordinate_values=coordinate_values,
            axis_ids=axis_ids,
            axis_values=axis_values,
            flag_values_ids=flag_values_ids,
            flag_values_values=flag_values_values,
            flag_meanings_ids=flag_meanings_ids,
            flag_meanings_values=flag_meanings_values,
            var_extra_attr_key_ids=var_extra_attr_key_ids,
            var_extra_attr_key_values=var_extra_attr_key_values,
            var_extra_attr_value_ids=var_extra_attr_value_ids,
            var_extra_attr_value_values=var_extra_attr_value_values,
            var_extra_stores=var_extra_stores,
            variable_roles=variable_roles,
        )

        dimensions = (edited_parsed_data or {}).get("dimensions", [])
        netcdf_metadata_dict = {
            "global_attributes": global_attributes,
            "dimensions": dimensions,
            "variables": variables,
        }

        try:
            try:
                _check_submission_ownership(submission_id, require_editable=False)
            except (AuthenticationError, SubmissionAccessError, LookupError) as e:
                return (
                    no_update,
                    html.Div(str(e), style={"color": "#f76f6f", "fontSize": "12px"}),
                    no_update,
                    no_update,
                    no_update,
                    no_update,
                    no_update,
                    no_update,
                )
            with Session(postgres_engine) as session:
                portal.save_metadata(
                    session=session,
                    submission_id=submission_id,
                    netcdf_metadata_dict=netcdf_metadata_dict,
                    is_new_upload=False,
                )
        except Exception as e:
            log.exception("Failed to save netcdf metadata")
            return (
                no_update,
                html.Div(f"Failed to save metadata: {e}", style={"color": "#f76f6f", "fontSize": "12px"}),
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
            )

        global_extra_keys = _active_global_extra_keys(
            extra_attr_key_ids, extra_attr_key_values, extra_attrs_store
        )
        filename = (edited_parsed_data or {}).get("_filename") or (
            original_parsed_data or {}
        ).get("_filename")
        problems = portal.validate_metadata(
            netcdf_metadata_dict,
            original_parsed_data,
            global_extra_keys=global_extra_keys,
            filename=filename,
        )
        grid_rows = _persist_and_refresh_validation_counts(submission_id, problems)

        try:
            portal.enqueue_post_save_export(str(submission_id))
        except Exception:
            log.exception(
                "Failed to enqueue post-save export for submission_id=%s",
                submission_id,
            )

        def _dismissible_banner(text: str, button_id: str, *, is_warning: bool = False) -> html.Div:
            accent = "#f7b44f" if is_warning else "#38d9a9"
            bg = "rgba(247, 180, 79, 0.1)" if is_warning else "rgba(56, 217, 169, 0.1)"
            border = (
                "1px solid rgba(247, 180, 79, 0.3)"
                if is_warning
                else "1px solid rgba(56, 217, 169, 0.3)"
            )
            return html.Div(
                [
                    html.Span(text, style={"lineHeight": "1.2"}),
                    html.Button(
                        "×",
                        id=button_id,
                        n_clicks=0,
                        title="Dismiss",
                        style={
                            "background": "transparent",
                            "border": "none",
                            "color": accent,
                            "fontSize": "16px",
                            "lineHeight": "1",
                            "cursor": "pointer",
                            "padding": "0 2px",
                            "marginLeft": "12px",
                        },
                    ),
                ],
                style={
                    "display": "flex",
                    "alignItems": "center",
                    "justifyContent": "space-between",
                    "backgroundColor": bg,
                    "border": border,
                    "borderRadius": "4px",
                    "color": accent,
                    "padding": "5px 12px",
                    "fontSize": "12.5px",
                    "marginBottom": "8px",
                },
            )

        errors = [p for p in problems if p["severity"] == "error"]
        warnings = [p for p in problems if p["severity"] == "warning"]
        close_after_save = ctx.triggered_id == "btn-save-close-metadata"
        validation_mode = {"loud_for": submission_id}

        if not close_after_save:
            if errors:
                msg = (
                    f"Saved as draft. {len(errors)} thing{'s' if len(errors) != 1 else ''} "
                    f"still need fixing before this can be submitted."
                )
                modal_banner = _dismissible_banner(
                    msg, "btn-dismiss-modal-save-status", is_warning=True
                )
            else:
                warn_suffix = (
                    f" ({len(warnings)} warning{'s' if len(warnings) != 1 else ''} remaining)"
                    if warnings
                    else ""
                )
                modal_banner = _dismissible_banner(
                    f"✅ Metadata saved{warn_suffix}.",
                    "btn-dismiss-modal-save-status",
                    is_warning=False,
                )
            return (
                no_update,
                modal_banner,
                no_update,
                no_update,
                no_update,
                problems,
                validation_mode,
                grid_rows,
            )

        if errors:
            top_banner = build_banner(
                f"Saved as draft. {len(errors)} thing{'s' if len(errors) != 1 else ''} "
                f"still need fixing before this can be submitted.",
                tone="warn",
            )
        else:
            top_banner = build_banner("✅ Metadata successfully saved.", tone="ok")

        return (
            top_banner,
            [],
            {"display": "none"},
            _PANEL_CLOSED,
            _OVERLAY_HIDDEN,
            [],
            validation_mode,
            grid_rows,
        )

    @app.callback(
        Output("notifications", "children", allow_duplicate=True),
        Input("btn-dismiss-notification", "n_clicks"),
        prevent_initial_call=True,
    )
    def dismiss_notification(n_clicks):
        if not n_clicks:
            raise PreventUpdate
        return None

    @app.callback(
        Output("metadata-save-status", "children", allow_duplicate=True),
        Input("btn-dismiss-modal-save-status", "n_clicks"),
        prevent_initial_call=True,
    )
    def dismiss_modal_save_status(n_clicks):
        if not n_clicks:
            raise PreventUpdate
        return []

    @app.callback(
        Output("edited-parsed-data-store", "data", allow_duplicate=True),
        Output("metadata-diff-store", "data", allow_duplicate=True),
        Output("metadata-problems-store", "data", allow_duplicate=True),
        Input({"type": "nc-global-field", "field": ALL}, "value"),
        Input({"type": "nc-extra-attr-key", "index": ALL}, "value"),
        Input({"type": "nc-extra-attr-value", "index": ALL}, "value"),
        Input("nc-vars-store", "data"),
        Input({"type": "nc-var-standard-name", "index": ALL}, "value"),
        Input({"type": "nc-var-long-name", "index": ALL}, "value"),
        Input({"type": "nc-var-units", "index": ALL}, "value"),
        Input({"type": "nc-var-fill-value", "index": ALL}, "value"),
        Input({"type": "nc-var-coordinates", "index": ALL}, "value"),
        Input({"type": "nc-var-axis", "index": ALL}, "value"),
        Input({"type": "nc-var-flag-values", "index": ALL}, "value"),
        Input({"type": "nc-var-flag-meanings", "index": ALL}, "value"),
        Input({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "value"),
        Input({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "value"),
        Input("nc-extra-attrs-store", "data"),
        Input({"type": "nc-var-extra-store", "index": ALL}, "data"),
        State({"type": "nc-global-field", "field": ALL}, "id"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-value", "index": ALL}, "id"),
        State({"type": "nc-var-standard-name", "index": ALL}, "id"),
        State({"type": "nc-var-long-name", "index": ALL}, "id"),
        State({"type": "nc-var-units", "index": ALL}, "id"),
        State({"type": "nc-var-fill-value", "index": ALL}, "id"),
        State({"type": "nc-var-coordinates", "index": ALL}, "id"),
        State({"type": "nc-var-axis", "index": ALL}, "id"),
        State({"type": "nc-var-flag-values", "index": ALL}, "id"),
        State({"type": "nc-var-flag-meanings", "index": ALL}, "id"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "id"),
        State("edited-parsed-data-store", "data"),
        State("original-parsed-data-store", "data"),
        State({"type": "nc-var-extra-store", "index": ALL}, "id"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def sync_edited_store(
        global_field_values,
        extra_attr_key_values,
        extra_attr_value_values,
        vars_store,
        standard_name_values,
        long_name_values,
        units_values,
        fill_values_values,
        coordinate_values,
        axis_values,
        flag_values_values,
        flag_meanings_values,
        var_extra_attr_key_values,
        var_extra_attr_value_values,
        extra_attrs_store,
        var_extra_store_data,
        global_field_ids,
        extra_attr_key_ids,
        extra_attr_value_ids,
        standard_name_ids,
        long_name_ids,
        units_ids,
        fill_value_ids,
        coordinate_ids,
        axis_ids,
        flag_values_ids,
        flag_meanings_ids,
        var_extra_attr_key_ids,
        var_extra_attr_value_ids,
        current_edited_data,
        original_data,
        var_extra_store_ids,
        submission_id,
    ):
        if current_edited_data is None:
            raise PreventUpdate

        triggered_props = {t.get("prop_id") for t in (ctx.triggered or [])}
        mounted_global_uids = {i["index"] for i in (extra_attr_key_ids or [])}
        expected_global_uids = {
            e["uid"] for e in (extra_attrs_store or []) if not e.get("removed")
        }
        mounted_var_store_uids = {i["index"] for i in (var_extra_store_ids or [])}
        expected_var_uids = {v["uid"] for v in (vars_store or []) if v.get("uid")}
        if (
            not vars_store
            or "nc-vars-store.data" in triggered_props
            or current_edited_data.get("_submission_id") != submission_id
            or not expected_global_uids.issubset(mounted_global_uids)
            or not expected_var_uids.issubset(mounted_var_store_uids)
        ):
            raise PreventUpdate

        var_extra_stores = [
            {"id": i, "data": d} for i, d in zip(var_extra_store_ids, var_extra_store_data)
        ]

        global_attributes = build_global_attributes_dict_from_fields(
            global_field_ids=global_field_ids,
            global_field_values=global_field_values,
            extra_attr_key_ids=extra_attr_key_ids,
            extra_attr_key_values=extra_attr_key_values,
            extra_attr_value_ids=extra_attr_value_ids,
            extra_attr_value_values=extra_attr_value_values,
            extra_attrs_store=extra_attrs_store,
        )

        variables = build_variables_list(
            vars_store=vars_store,
            standard_name_ids=standard_name_ids,
            standard_name_values=standard_name_values,
            long_name_ids=long_name_ids,
            long_name_values=long_name_values,
            units_ids=units_ids,
            units_values=units_values,
            fill_value_ids=fill_value_ids,
            fill_value_values=fill_values_values,
            coordinate_ids=coordinate_ids,
            coordinate_values=coordinate_values,
            axis_ids=axis_ids,
            axis_values=axis_values,
            flag_values_ids=flag_values_ids,
            flag_values_values=flag_values_values,
            flag_meanings_ids=flag_meanings_ids,
            flag_meanings_values=flag_meanings_values,
            var_extra_attr_key_ids=var_extra_attr_key_ids,
            var_extra_attr_key_values=var_extra_attr_key_values,
            var_extra_attr_value_ids=var_extra_attr_value_ids,
            var_extra_attr_value_values=var_extra_attr_value_values,
            var_extra_stores=var_extra_stores,
            variable_roles=variable_roles,
        )

        next_edited_data = {
            **current_edited_data,
            "global_attributes": global_attributes,
            "variables": variables,
            "_global_extra_keys": _active_global_extra_keys(
                extra_attr_key_ids, extra_attr_key_values, extra_attrs_store
            ),
        }

        has_matching_orig = (
            isinstance(original_data, dict)
            and original_data.get("_submission_id") == submission_id
        )
        next_diff = (
            portal.build_diff(original_data, next_edited_data)
            if has_matching_orig
            else no_update
        )
        next_problems = portal.validate_metadata(
            next_edited_data,
            original_data if has_matching_orig else None,
            global_extra_keys=next_edited_data.get("_global_extra_keys"),
            filename=next_edited_data.get("_filename"),
        )
        for p in next_problems:
            p["_submission_id"] = submission_id

        return next_edited_data, next_diff, next_problems

    @app.callback(
        Output("metadata-diff-store", "data"),
        Input("original-parsed-data-store", "data"),
        State("edited-parsed-data-store", "data"),
        prevent_initial_call=True,
    )
    def compute_metadata_diff(original, current):
        if not original or not current:
            return None
        if original.get("_submission_id") != current.get("_submission_id"):
            raise PreventUpdate
        return portal.build_diff(original, current)

    @app.callback(
        Output("metadata-problems-store", "data"),
        Input("original-parsed-data-store", "data"),
        State("edited-parsed-data-store", "data"),
        prevent_initial_call=True,
    )
    def compute_metadata_problems(original, current):
        if not current:
            return []
        sub_id = current.get("_submission_id")
        if (
            original
            and original.get("_submission_id")
            and sub_id
            and original.get("_submission_id") != sub_id
        ):
            raise PreventUpdate

        problems = portal.validate_metadata(
            current,
            original,
            global_extra_keys=current.get("_global_extra_keys"),
            filename=current.get("_filename"),
        )
        for p in problems:
            p["_submission_id"] = sub_id
        return problems

    @app.callback(
        Output("metadata-validation-mode", "data"),
        Input("btn-save-metadata", "n_clicks"),
        Input("btn-save-close-metadata", "n_clicks"),
        Input("metadata-load-signal-store", "data"),
        Input("newly-uploaded-data-file", "data"),
        State("current-submission", "data"),
        State("metadata-validation-mode", "data"),
        prevent_initial_call=True,
    )
    def set_validation_mode(
        save_clicks, save_close_clicks, load_signal, newly_uploaded, submission_id, current_mode
    ):
        current_mode = current_mode or {}
        trigger = ctx.triggered_id

        if not submission_id:
            return current_mode

        if trigger == "newly-uploaded-data-file":
            current_mode["quiet_for"] = submission_id
            if current_mode.get("loud_for") == submission_id:
                current_mode["loud_for"] = None
            return current_mode

        if trigger in ("btn-save-metadata", "btn-save-close-metadata"):
            current_mode["loud_for"] = submission_id
            if current_mode.get("quiet_for") == submission_id:
                current_mode["quiet_for"] = None
            return current_mode

        if trigger == "metadata-load-signal-store":
            if not load_signal:
                return current_mode
            if current_mode.get("quiet_for") == submission_id:
                return current_mode

            with Session(postgres_engine) as session:
                oads_id = get_oads_metadata_id(session, submission_id)
                if oads_id is not None:
                    has_saved = session.execute(
                        select(NetcdfGlobalAttributes.id).where(
                            NetcdfGlobalAttributes.oads_metadata_id == oads_id
                        )
                    ).scalar_one_or_none()
                    if has_saved is not None:
                        current_mode["loud_for"] = submission_id
                        return current_mode

        return current_mode

    @app.callback(
        Output("metadata-changes-title", "children"),
        Output("metadata-changes-count-changed", "children"),
        Output("metadata-changes-count-added", "children"),
        Output("metadata-changes-count-removed", "children"),
        Input("metadata-diff-store", "data"),
        prevent_initial_call=True,
    )
    def update_changes_bar(diff):
        if not diff:
            raise PreventUpdate
        counts = summarize_diff_counts(diff)
        total = counts["changed"] + counts["added"] + counts["removed"]
        title = (
            f"{total} change{'s' if total != 1 else ''} since import"
            if total
            else "No changes since import"
        )
        history = diff.get("file_history") or []
        if len(history) > 1:
            title = f"{title} · {len(history)} file versions"
        return title, str(counts["changed"]), str(counts["added"]), str(counts["removed"])

    @app.callback(
        Output("metadata-changes-ledger", "style"),
        Output("metadata-changes-chevron", "style"),
        Input("metadata-changes-bar", "n_clicks"),
        State("metadata-changes-ledger", "style"),
        prevent_initial_call=True,
    )
    def toggle_changes_ledger(n_clicks, current_style):
        is_open = current_style.get("display") != "none"
        new_display = "none" if is_open else "block"
        return (
            {**current_style, "display": new_display},
            {
                "color": "#666",
                "fontSize": "10px",
                "transform": "none" if is_open else "rotate(90deg)",
            },
        )

    @app.callback(
        Output("metadata-changes-ledger", "children"),
        Input("metadata-diff-store", "data"),
        prevent_initial_call=True,
    )
    def update_changes_ledger(diff):
        if not diff:
            raise PreventUpdate
        return build_ledger_children(diff)

    @app.callback(
        Output({"type": "sidebar-tab-count", "index": ALL}, "children"),
        Output({"type": "sidebar-tab-count", "index": ALL}, "style"),
        Output({"type": "sidebar-tab-warning-count", "index": ALL}, "children"),
        Output({"type": "sidebar-tab-warning-count", "index": ALL}, "style"),
        Input("metadata-problems-store", "data"),
        Input("metadata-validation-mode", "data"),
        Input("current-submission", "data"),
        prevent_initial_call=True,
    )
    def update_sidebar_counts(problems, mode, submission_id):
        all_problems = [
            p for p in (problems or []) if p.get("_submission_id") in (None, submission_id)
        ]

        error_counts: dict[str, int] = {}
        for p in all_problems:
            if p["severity"] == "error":
                error_counts[p["scope"]] = error_counts.get(p["scope"], 0) + 1

        warning_counts: dict[str, int] = {}
        for p in all_problems:
            if p["severity"] == "warning":
                warning_counts[p["scope"]] = warning_counts.get(p["scope"], 0) + 1

        error_children, error_styles = [], []
        for match in ctx.outputs_list[0]:
            n = error_counts.get(_SCOPE_BY_TAB.get(match["id"]["index"]), 0)
            error_children.append(str(n) if n else [])
            error_styles.append(_COUNT_STYLE if n else {"display": "none"})

        warning_children, warning_styles = [], []
        for match in ctx.outputs_list[2]:
            n = warning_counts.get(_SCOPE_BY_TAB.get(match["id"]["index"]), 0)
            warning_children.append(str(n) if n else [])
            warning_styles.append(_WARNING_COUNT_STYLE if n else {"display": "none"})

        return error_children, error_styles, warning_children, warning_styles