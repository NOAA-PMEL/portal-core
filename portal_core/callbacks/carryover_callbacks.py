"""Callbacks for optional metadata edit carry-over on replacement file uploads."""
import dash_design_kit as ddk
from dash import Input, Output, State, ctx, html, no_update
from dash.exceptions import PreventUpdate

from portal_core.engine import PortalEngine


def _format_carryover_summary(matched: dict) -> str:
    glob_count = (
        len(matched.get("global", {}))
        + len(matched.get("extra_global", {}))
        + len(matched.get("removed_extra_global", []))
    )
    var_map = matched.get("variables", {})
    var_attr_count = sum(
        len(v.get("fields", {}))
        + len(v.get("extra_attrs", {}))
        + len(v.get("removed_extra_attrs", []))
        for v in var_map.values()
    )
    deleted_var_count = len(matched.get("deleted_variables", []))

    parts = []
    if glob_count:
        parts.append(f"{glob_count} global attribute{'s' if glob_count != 1 else ''}")
    if var_attr_count:
        var_count = len(var_map)
        parts.append(
            f"{var_attr_count} variable attribute{'s' if var_attr_count != 1 else ''} "
            f"across {var_count} variable{'s' if var_count != 1 else ''}"
        )
    if deleted_var_count:
        parts.append(
            f"{deleted_var_count} deleted variable{'s' if deleted_var_count != 1 else ''}"
        )
    detail = ", ".join(parts) if parts else f"{matched.get('total_count', 0)} edit(s)"
    return f"Previous portal edits match this file ({detail}). Apply them to the updated file?"


def register_carryover_callbacks(app, portal):
    """Register carry-over banner and apply/dismiss callbacks."""

    @app.callback(
        Output("carryover-edits-banner", "style"),
        Output("carryover-edits-summary", "children"),
        Input("pending-carryover-edits-store", "data"),
        Input("current-submission", "data"),
    )
    def render_carryover_banner(pending_store, submission_id):
        base_style = {
            "display": "none",
            "alignItems": "center",
            "justifyContent": "space-between",
            "gap": "12px",
            "backgroundColor": "rgba(56, 217, 169, 0.10)",
            "borderBottom": "1px solid rgba(56, 217, 169, 0.35)",
            "padding": "9px 22px",
            "flexShrink": 0,
        }
        if (
            not isinstance(pending_store, dict)
            or not submission_id
            or pending_store.get("submission_id") != submission_id
        ):
            return base_style, ""

        matched = pending_store.get("matched") or {}
        if matched.get("total_count", 0) <= 0:
            return base_style, ""

        return {**base_style, "display": "flex"}, _format_carryover_summary(matched)

    # Only register the apply/dismiss callback when the active portal implements the hook
    if type(portal).apply_carryover_edits is PortalEngine.apply_carryover_edits:
        return

    @app.callback(
        Output("pending-carryover-edits-store", "data", allow_duplicate=True),
        Output("edited-parsed-data-store", "data", allow_duplicate=True),
        Output("metadata-load-signal-store", "data", allow_duplicate=True),
        Output("submissions", "rowData", allow_duplicate=True),
        Output("notifications", "children", allow_duplicate=True),
        Input("btn-apply-carryover-edits", "n_clicks"),
        Input("btn-dismiss-carryover-edits", "n_clicks"),
        State("pending-carryover-edits-store", "data"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def handle_carryover_action(apply_clicks, dismiss_clicks, pending_store, submission_id):
        trigger = ctx.triggered_id
        if trigger == "btn-dismiss-carryover-edits":
            return None, no_update, no_update, no_update, no_update

        if trigger != "btn-apply-carryover-edits" or not isinstance(pending_store, dict):
            raise PreventUpdate

        if not submission_id or pending_store.get("submission_id") != submission_id:
            return None, no_update, no_update, no_update, no_update

        matched = pending_store.get("matched") or {}
        result = portal.apply_carryover_edits(submission_id, matched)
        if result is None:
            return None, no_update, no_update, no_update, no_update

        edited_metadata, load_signal, grid_rows = result
        count = matched.get("total_count", 0)
        notice = ddk.Notification(
            title="Carried Over Prior Edits",
            children=[html.P(f"Applied {count} matching edit{'s' if count != 1 else ''} from your previous version.")],
            user_dismiss=True,
            type="info",
            timeout=4000,
            className="makewhite",
        )
        return None, edited_metadata, load_signal, grid_rows, [notice]