from __future__ import annotations

import copy
import os
import time
from typing import Any

from dash import ALL, Input, Output, State, ctx, html, no_update
from dash.exceptions import PreventUpdate
from sqlalchemy import select
from sqlalchemy.orm import Session

from portal_core.constants import (
    _OVERLAY_HIDDEN,
    _PANEL_CLOSED,
    UPLOAD_DIRECTORY,
    postgres_engine,
)
from portal_core.layouts import (
    build_ledger_children,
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
from portal_core.utils.metadata_diff import summarize_diff_counts
from portal_core.utils.netcdf_parser import _sanitize_for_json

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
# Upload Parse, DB Load, Save, Live Sync & Changes Ledger Callbacks
# ---------------------------------------------------------------------------
def register_netcdf_save_callbacks(app, portal) -> None:
    variable_roles = portal.get_variable_roles()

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