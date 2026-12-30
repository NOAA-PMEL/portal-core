from __future__ import annotations

import uuid

from dash import ALL, MATCH, Input, Output, Patch, State, ctx, html, no_update
from dash.exceptions import PreventUpdate

from portal_core.callbacks.netcdf_save_callbacks import (
    error_count_by_variable,
    variable_problems_by_name,
    warning_count_by_variable,
)
from portal_core.layouts import (
    _err_text,
    _extra_attr_row,
    _extra_attr_row_children,
    _var_card_body_children,
    _var_err_pill_style,
    _var_warn_pill_style,
    diff_badge_children,
    diff_badge_style,
)


def register_variables_callbacks(app, portal) -> None:
    variable_roles = portal.get_variable_roles()
    extra_section_fields = set(getattr(portal, "extra_section_fields", None) or ())

    filter_accent = "#4f8ef7"
    var_type_labels = {"all": "total"}
    var_group_order: list[tuple[str, str]] = []
    if "coordinate" in variable_roles:
        var_group_order.append(("coordinate", "Coordinate Variables"))
    for role_key, cfg in variable_roles.items():
        lbl = cfg.get("label", role_key)
        var_type_labels[role_key] = lbl if lbl.isupper() else role_key
        if role_key != "coordinate":
            var_group_order.append((role_key, f"{lbl} Variables"))

    visible_var_fields = {
        spec["field"]
        for cfg in variable_roles.values()
        for spec in cfg.get("fields", ())
    }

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
        Output({"type": "nc-var-extra-store", "index": ALL}, "data", allow_duplicate=True),
        Output({"type": "nc-var-extra-attr-row", "index": ALL, "attr_uid": ALL}, "children", allow_duplicate=True),
        Output({"type": "nc-var-extra-attr-row", "index": ALL, "attr_uid": ALL}, "style", allow_duplicate=True),
        Input({"type": "btn-action-nc-var-extra-attr", "index": ALL, "attr_uid": ALL}, "n_clicks"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-key", "index": ALL, "attr_uid": ALL}, "value"),
        State({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-value", "index": ALL, "attr_uid": ALL}, "value"),
        State({"type": "nc-var-extra-attr-row", "index": ALL, "attr_uid": ALL}, "id"),
        State({"type": "nc-var-extra-attr-row", "index": ALL, "attr_uid": ALL}, "style"),
        State({"type": "nc-var-extra-store", "index": ALL}, "id"),
        State({"type": "nc-var-extra-store", "index": ALL}, "data"),
        prevent_initial_call=True,
    )
    def toggle_var_extra_attr_row(
        n_clicks_list,
        key_ids,
        key_values,
        value_ids,
        value_values,
        row_ids,
        row_styles,
        store_ids,
        store_datas,
    ):
        triggered = ctx.triggered or []
        if len(triggered) != 1 or not triggered[0].get("value") or not isinstance(ctx.triggered_id, dict):
            raise PreventUpdate

        target_var_uid = ctx.triggered_id["index"]
        target_attr_uid = ctx.triggered_id["attr_uid"]
        target_pair = (target_var_uid, target_attr_uid)

        target_entry = None
        for s_id, s_data in zip(store_ids or [], store_datas or []):
            if s_id["index"] == target_var_uid:
                target_entry = next((e for e in (s_data or []) if e["uid"] == target_attr_uid), None)
                break
        if target_entry is None:
            raise PreventUpdate

        keys_by_pair = {
            (i["index"], i["attr_uid"]): v for i, v in zip(key_ids or [], key_values or [])
        }
        vals_by_pair = {
            (i["index"], i["attr_uid"]): v for i, v in zip(value_ids or [], value_values or [])
        }
        is_original = bool(target_entry.get("is_original", False))
        new_removed = not bool(target_entry.get("removed", False))

        updated_stores = []
        for s_id, s_data in zip(store_ids or [], store_datas or []):
            if s_id["index"] != target_var_uid:
                updated_stores.append(no_update)
                continue
            current_data = s_data or []
            if not is_original:
                updated_stores.append([e for e in current_data if e["uid"] != target_attr_uid])
            else:
                updated_stores.append([
                    {**e, "removed": new_removed} if e["uid"] == target_attr_uid else e
                    for e in current_data
                ])

        row_children_out = []
        row_styles_out = []
        if not is_original:
            for r_id, r_style in zip(row_ids or [], row_styles or []):
                if (r_id["index"], r_id["attr_uid"]) == target_pair:
                    row_children_out.append([])
                    row_styles_out.append({**(r_style or {}), "display": "none"})
                else:
                    row_children_out.append(no_update)
                    row_styles_out.append(no_update)
            return updated_stores, row_children_out, row_styles_out

        row_key = keys_by_pair.get(target_pair, target_entry.get("key", ""))
        row_val = vals_by_pair.get(target_pair, target_entry.get("value", ""))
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
            uid=target_attr_uid,
            key=row_key,
            value=row_val,
            var_uid=target_var_uid,
            removed=new_removed,
            is_original=True,
        )
        for r_id in row_ids or []:
            if (r_id["index"], r_id["attr_uid"]) == target_pair:
                row_children_out.append(updated_children)
                row_styles_out.append(row_container_style)
            else:
                row_children_out.append(no_update)
                row_styles_out.append(no_update)
        return updated_stores, row_children_out, row_styles_out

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