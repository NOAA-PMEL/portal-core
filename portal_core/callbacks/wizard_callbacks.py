import time
import dash_design_kit as ddk
from dash import Input, Output, State, callback_context, exceptions, html, no_update
from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import (
    VISIBLE_BLOCK, _OVERLAY_HIDDEN, _OVERLAY_VISIBLE,
    _PANEL_CLOSED, _PANEL_OPEN, metadata_url, postgres_engine,
)
from portal_core.models import Submission
from portal_core.utils import (
    create_file_list_from_dataframe, create_submission_id,
    get_data_files, get_submissions_with_file_lists,
)
from portal_core.utils.auth_utils import (
    AuthenticationError, SubmissionAccessError,
    get_or_create_current_user, require_submission_access,
)


def register_wizard_callbacks(app):
    """Register all wizard-related callbacks."""

    @app.callback(
        [
            Output("wizard-panel", "style"),
            Output("wizard-overlay", "style"),
            Output("current-step", "data"),
            Output("current-submission", "data"),
            Output("wizard-file-list", "children", allow_duplicate=True),
            Output("wizard-supplemental-list", "children", allow_duplicate=True),
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("open-metadata-store", "data", allow_duplicate=True),
            Output("new-submission-ids", "data", allow_duplicate=True),
        ],
        [
            Input("new-submission", "n_clicks"),
            Input("btn-close-wizard", "n_clicks"),
            Input("wizard-overlay", "n_clicks"),
            Input("edit-click-store", "data"),
        ],
        [
            State("current-step", "data"),
            State("current-submission", "data"),
            State("dashboard-user", "data"),
            State("submissions", "rowData"),
        ],
        prevent_initial_call=True,
    )
    def toggle_wizard(
        new_clicks, close_clicks, overlay_clicks, edit_row,
        current_step, current_submission, dashboard_user, current_submissions_row_data,
    ):
        ctx = callback_context
        closed_default = [_PANEL_CLOSED, _OVERLAY_HIDDEN, 0, current_submission] + [no_update] * 6
        if not ctx.triggered:
            return closed_default

        trigger_id = ctx.triggered[0]["prop_id"].split(".")[0]
        empty_data_msg = (
            "No data files uploaded yet"
            if get_config().ALLOW_MULTIPLE_DATA_FILES
            else "No data file uploaded yet"
        )

        if ctx.triggered_id == "edit-click-store":
            if not edit_row or not edit_row.get("db_id"):
                raise exceptions.PreventUpdate
            db_id = edit_row["db_id"]
            target = edit_row.get("target", "step-1")
            try:
                with Session(postgres_engine) as session:
                    user = get_or_create_current_user(session)
                    require_submission_access(session, db_id, user, require_editable=False)
            except (AuthenticationError, SubmissionAccessError, LookupError):
                raise exceptions.PreventUpdate

            data_list = create_file_list_from_dataframe(
                get_data_files(db_id, "data"), db_id,
                show_delete=True, context="wizard", empty_message=empty_data_msg,
            )
            supp_list = create_file_list_from_dataframe(
                get_data_files(db_id, "supplemental"), db_id,
                show_delete=True, context="wizard", empty_message="No supplemental files uploaded yet",
            )
            if target == "metadata":
                return _PANEL_CLOSED, _OVERLAY_HIDDEN, 0, db_id, data_list, supp_list, no_update, no_update, time.time(), no_update
            step_num = 2 if target == "step-2" else 1
            return _PANEL_OPEN, _OVERLAY_VISIBLE, step_num, db_id, data_list, supp_list, no_update, no_update, no_update, no_update

        if trigger_id in ["btn-close-wizard", "wizard-overlay"]:
            return _PANEL_CLOSED, _OVERLAY_HIDDEN, current_step, None, no_update, no_update, no_update, no_update, no_update, no_update

        if trigger_id == "new-submission":
            if new_clicks is None:
                return [no_update] * 10
            try:
                with Session(postgres_engine) as session:
                    user = get_or_create_current_user(session)
                    user_id = user.id
                    new_id = create_submission_id(user_id)
                    session.add(Submission(id=new_id, dashboard_user_id=user_id))
                    session.commit()
            except AuthenticationError:
                raise exceptions.PreventUpdate

            df_sub = get_submissions_with_file_lists(user_id, metadata_url).sort_values(by="date_created", ascending=False)
            if not df_sub.empty:
                df_sub["is_new"] = df_sub["id"].astype(str) == str(new_id)

            empty_style = {"color": "#999", "fontStyle": "italic", "padding": "10px"}
            return (
                _PANEL_OPEN, _OVERLAY_VISIBLE, 1, new_id,
                html.Div(empty_data_msg, style=empty_style),
                html.Div("No supplemental files uploaded yet", style=empty_style),
                df_sub.to_dict("records"), VISIBLE_BLOCK, no_update, [str(new_id)],
            )

        return closed_default

    @app.callback(Output("step-title", "children"), Input("current-step", "data"))
    def update_step_title(step):
        return "" if step == 0 else f"Step {step} of 3"

    @app.callback(
        [Output("step-1-container", "style"), Output("step-2-container", "style"), Output("step-3-container", "style")],
        Input("current-step", "data"),
    )
    def toggle_step_visibility(step):
        hidden, visible = {"display": "none"}, {"display": "block"}
        if step == 1:
            return visible, hidden, hidden
        if step == 2:
            return hidden, visible, hidden
        if step == 3:
            return hidden, hidden, visible
        return hidden, hidden, hidden

    def _check_wizard_scan_block(submission_id, step_filter=None):
        """
        Return a ddk.Notification if any file in the submission (or current step's category)
        is still scanning or quarantined/errored; otherwise return None.
        """
        if not submission_id:
            return None
        categories = (
            ["data"]
            if step_filter == 1
            else ["supplemental"]
            if step_filter == 2
            else ["data", "supplemental"]
        )
        scanning_names = []
        blocked_names = []
        for cat in categories:
            df_files = get_data_files(submission_id, cat)
            if df_files.empty or "scan_status" not in df_files.columns:
                continue
            for _, row in df_files.iterrows():
                status = str(row["scan_status"] or "clean").strip().lower()
                fname = str(row["filename"])
                if status in ("pending_scan", "scanning"):
                    scanning_names.append(fname)
                elif status != "clean":
                    blocked_names.append(fname)

        if scanning_names:
            return ddk.Notification(
                title="Malware Scan In Progress",
                children=[
                    html.P(
                        f"Please wait for security scanning to finish before continuing: {', '.join(scanning_names)}"
                    )
                ],
                user_dismiss=True,
                type="info",
                timeout=4000,
                className="makewhite",
            )
        if blocked_names:
            return ddk.Notification(
                title="Quarantined File Must Be Deleted",
                children=[
                    html.P(
                        f"Delete the flagged file(s) before continuing: {', '.join(blocked_names)}"
                    )
                ],
                user_dismiss=True,
                type="danger",
                timeout=6000,
                className="makewhite",
            )
        return None

    @app.callback(
        [
            Output("current-step", "data", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
        ],
        Input("btn-wizard-next", "n_clicks"),
        [State("current-step", "data"), State("current-submission", "data")],
        prevent_initial_call=True,
    )
    def next_step(n_clicks, current_step, current_submission):
        if n_clicks is None:
            return current_step, no_update
        blocker = _check_wizard_scan_block(current_submission, step_filter=current_step)
        if blocker is not None:
            return current_step, [blocker]
        return min(current_step + 1, 3), no_update

    @app.callback(
        Output("current-step", "data", allow_duplicate=True),
        Input("btn-wizard-back", "n_clicks"), State("current-step", "data"), prevent_initial_call=True,
    )
    def previous_step(n_clicks, current_step):
        return current_step if n_clicks is None else max(current_step - 1, 1)

    @app.callback(
        [Output("btn-wizard-next", "style"), Output("btn-start-submission", "style")],
        Input("current-step", "data"),
    )
    def toggle_footer_buttons(current_step):
        next_base = {
            "padding": "10px 20px", "backgroundColor": "#444", "color": "lightblue",
            "border": "1px solid #555", "borderRadius": "4px", "cursor": "pointer",
            "textDecoration": "underline", "fontSize": "14px", "fontWeight": "bold",
        }
        submit_base = {
            "padding": "10px 20px", "backgroundColor": "#0066cc", "color": "#ffffff",
            "border": "1px solid #0052a3", "borderRadius": "4px", "cursor": "pointer",
            "fontSize": "14px", "fontWeight": "bold",
        }
        if current_step == 3:
            return [{**next_base, "display": "none"}, submit_base]
        return [next_base, {**submit_base, "display": "none"}]

    @app.callback(
        [
            Output("wizard-panel", "style", allow_duplicate=True),
            Output("wizard-overlay", "style", allow_duplicate=True),
            Output("current-step", "data", allow_duplicate=True),
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("current-submission", "data", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
        ],
        Input("btn-start-submission", "n_clicks"),
        [State("current-submission", "data"), State("dashboard-user", "data"), State("new-submission-ids", "data")],
        prevent_initial_call=True,
    )
    def start_submission(n_clicks, current_submission, dashboard_user, new_ids):
        if n_clicks is None:
            return [no_update] * 7
        try:
            with Session(postgres_engine) as session:
                user_id = get_or_create_current_user(session).id
        except AuthenticationError:
            raise exceptions.PreventUpdate

        blocker = _check_wizard_scan_block(current_submission, step_filter=None)
        if blocker is not None:
            return [no_update, no_update, no_update, no_update, no_update, no_update, [blocker]]

        df_sub = get_submissions_with_file_lists(user_id, metadata_url).sort_values(by="date_created", ascending=False)
        if not df_sub.empty:
            df_sub["is_new"] = df_sub["id"].astype(str).isin([str(i) for i in (new_ids or [])])

        note = html.Div(
            "✅ Submission successfully updated.",
            style={
                "backgroundColor": "rgba(56, 217, 169, 0.1)", "border": "1px solid rgba(56, 217, 169, 0.3)",
                "borderRadius": "4px", "color": "#38d9a9", "padding": "10px 14px",
                "fontSize": "13px", "marginBottom": "10px",
            },
        )
        return [_PANEL_CLOSED, _OVERLAY_HIDDEN, 0, df_sub.to_dict("records"), VISIBLE_BLOCK, None, note]