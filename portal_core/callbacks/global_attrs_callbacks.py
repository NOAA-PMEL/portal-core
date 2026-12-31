from __future__ import annotations

import time
import uuid

from dash import ALL, MATCH, Input, Output, Patch, State, ctx, html, no_update
from dash.exceptions import PreventUpdate

from portal_core.callbacks.netcdf_save_callbacks import (
    GLOBAL,
    global_extra_problems_by_field,
    global_problems_by_field,
)
from portal_core.layouts import (
    _dimension_strip,
    _err_text,
    _extra_attr_row,
    _extra_attr_row_children,
    _imported_var_card,
    diff_badge_children,
    diff_badge_style,
)
from portal_core.utils import app_logger as log
from portal_core.utils.metadata_diff import _coerce_enum
from portal_core.utils.netcdf_parser import _format_value_for_ui


def register_global_attrs_callbacks(app, portal) -> None:
    variable_roles = portal.get_variable_roles()
    dropdown_global_fields = {
        spec["field"]
        for spec in (portal.global_attribute_fields or ())
        if spec.get("kind") == "dropdown"
    }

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
        Output("nc-extra-attrs-store", "data", allow_duplicate=True),
        Output({"type": "nc-extra-attr-row", "index": ALL}, "children", allow_duplicate=True),
        Output({"type": "nc-extra-attr-row", "index": ALL}, "style", allow_duplicate=True),
        Input({"type": "btn-action-nc-extra-attr", "index": ALL}, "n_clicks"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-key", "index": ALL}, "value"),
        State({"type": "nc-extra-attr-value", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-value", "index": ALL}, "value"),
        State({"type": "nc-extra-attr-row", "index": ALL}, "id"),
        State({"type": "nc-extra-attr-row", "index": ALL}, "style"),
        State("nc-extra-attrs-store", "data"),
        prevent_initial_call=True,
    )
    def toggle_global_attribute_row(
        n_clicks_list,
        key_ids,
        key_values,
        value_ids,
        value_values,
        row_ids,
        row_styles,
        store,
    ):
        triggered = ctx.triggered or []
        if len(triggered) != 1 or not triggered[0].get("value") or not isinstance(ctx.triggered_id, dict):
            raise PreventUpdate

        target_uid = ctx.triggered_id["index"]
        store = store or []
        entry = next((e for e in store if e["uid"] == target_uid), None)
        if entry is None:
            raise PreventUpdate

        keys_by_uid = {i["index"]: v for i, v in zip(key_ids or [], key_values or [])}
        vals_by_uid = {i["index"]: v for i, v in zip(value_ids or [], value_values or [])}
        is_original = bool(entry.get("is_original", False))

        row_children_out = []
        row_styles_out = []

        if not is_original:
            next_store = [e for e in store if e["uid"] != target_uid]
            for r_id, r_style in zip(row_ids or [], row_styles or []):
                if r_id["index"] == target_uid:
                    row_children_out.append([])
                    row_styles_out.append({**(r_style or {}), "display": "none"})
                else:
                    row_children_out.append(no_update)
                    row_styles_out.append(no_update)
            return next_store, row_children_out, row_styles_out

        new_removed = not bool(entry.get("removed", False))
        next_store = [
            {**e, "removed": new_removed} if e["uid"] == target_uid else e
            for e in store
        ]
        row_key = keys_by_uid.get(target_uid, entry.get("key", ""))
        row_val = vals_by_uid.get(target_uid, entry.get("value", ""))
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
        updated_children = _extra_attr_row_children(
            uid=target_uid,
            key=row_key,
            value=row_val,
            var_uid=None,
            removed=new_removed,
            is_original=True,
        )
        for r_id in row_ids or []:
            if r_id["index"] == target_uid:
                row_children_out.append(updated_children)
                row_styles_out.append(row_container_style)
            else:
                row_children_out.append(no_update)
                row_styles_out.append(no_update)
        return next_store, row_children_out, row_styles_out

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
        State("edited-parsed-data-store", "data"),
        prevent_initial_call="initial_duplicate",
    )
    def load_and_render_metadata_from_db(
        metadata_store, submission_id, original_store, modal_style, edited_store
    ):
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

        # Lightweight signal payloads omit global_attributes/variables to avoid duplicating stores;
        # hydrate from edited-parsed-data-store while staying compatible with full-dict signals.
        if (
            isinstance(metadata_store, dict)
            and not metadata_store.get("global_attributes")
            and not metadata_store.get("variables")
            and isinstance(edited_store, dict)
            and (edited_store.get("global_attributes") or edited_store.get("variables"))
            and (
                not metadata_store.get("_submission_id")
                or edited_store.get("_submission_id") == metadata_store.get("_submission_id")
            )
        ):
            signal_sub_id = metadata_store.get("_submission_id")
            signal_filename = metadata_store.get("_filename")
            signal_open = bool(metadata_store.get("_open_modal"))
            signal_orig = metadata_store.get("_original_dict")
            metadata_store = {
                **edited_store,
                "_submission_id": signal_sub_id or edited_store.get("_submission_id"),
                "_filename": signal_filename or edited_store.get("_filename"),
                "_open_modal": signal_open,
            }
            if signal_orig is not None:
                metadata_store["_original_dict"] = signal_orig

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