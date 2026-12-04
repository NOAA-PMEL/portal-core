"""
Callback for grid interactions (cell clicks, submissions grid).
"""
import json
import os
import shutil
from datetime import datetime
from distutils.dir_util import copy_tree
from pathlib import Path

import bagit
import dash_design_kit as ddk
import pandas as pd
from dash import Input, Output, State, exceptions, html, no_update
from pydantic import TypeAdapter
from pydantic.json import pydantic_encoder
from sqlalchemy.orm import Session

import portal_core.sftp.local_sftp as lsftp
from portal_core.constants import (
    ARCHIVE_DIRECTORY,
    BAG_DIRECTORY,
    HIDDEN_BLOCK,
    TAR_DIRECTORY,
    UPLOAD_DIRECTORY,
    VISIBLE_BLOCK,
    metadata_url,
    postgres_engine,
)
from portal_core.models.metadata import SubmissionSchema
from portal_core.utils import (
    app_logger as log,
    clone_submission,
    delete_submission,
    get_data_files,
    get_submissions_with_file_lists,
)
from portal_core.utils.auth_utils import (
    AuthenticationError,
    SubmissionAccessError,
    get_or_create_current_user,
    require_submission_access,
)


def register_grid_callbacks(app, sha256sum_func, portal):
    """Register grid interaction callbacks."""

    @app.callback(
        [
            Output("bulk-actions-bar", "style"),
            Output("selection-count", "children"),
            Output("selected-submissions", "data"),
        ],
        [
            Input("submissions", "selectedRows"),
        ],
        prevent_initial_call=True,
    )
    def handle_selection_change(selected_rows):
        if not selected_rows or len(selected_rows) == 0:
            return ({"display": "none"}, "", [])

        count = len(selected_rows)
        selected_ids = [row.get("id") for row in selected_rows if "id" in row]

        return (
            {
                "display": "flex",
                "alignItems": "center",
                "gap": "12px",
                "padding": "12px 20px",
                "background": "#1e1e1e",
                "borderRadius": "4px",
                "marginBottom": "12px",
                "border": "1px solid #555",
            },
            f"{count} submission{'s' if count != 1 else ''} selected",
            selected_ids,
        )

    @app.callback(
        [
            Output("delete-confirm-modal", "style"),
            Output("delete-modal-message", "children"),
            Output("pending-delete-ids", "data"),
        ],
        [Input("bulk-delete-btn", "n_clicks")],
        [State("selected-submissions", "data")],
        prevent_initial_call=True,
    )
    def show_delete_modal(n_clicks, selected_ids):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate

        count = len(selected_ids)
        noun = "submission" if count == 1 else "submissions"
        message = f"Are you sure you want to delete {count} {noun}?"
        return ({"display": "block"}, message, selected_ids)

    @app.callback(
        [
            Output("clone-confirm-modal", "style"),
            Output("clone-modal-message", "children"),
            Output("pending-clone-ids", "data"),
        ],
        [Input("bulk-clone-btn", "n_clicks")],
        [State("selected-submissions", "data")],
        prevent_initial_call=True,
    )
    def show_clone_modal(n_clicks, selected_ids):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate

        count = len(selected_ids)
        noun = "submission" if count == 1 else "submissions"
        message = (
            f"Full copies of {count} {noun} will be created - including all metadata. "
            f"DOIs will NOT be carried over. Clones will open as new drafts."
        )
        return ({"display": "block"}, message, selected_ids)

    @app.callback(
        [
            Output("clone-confirm-modal", "style", allow_duplicate=True),
            Output("pending-clone-ids", "data", allow_duplicate=True),
        ],
        [Input("clone-cancel-btn", "n_clicks")],
        prevent_initial_call=True,
    )
    def hide_clone_modal(n_clicks):
        if not n_clicks:
            raise exceptions.PreventUpdate
        return {"display": "none"}, []

    @app.callback(
        [
            Output("delete-confirm-modal", "style", allow_duplicate=True),
            Output("pending-delete-ids", "data", allow_duplicate=True),
        ],
        [Input("delete-cancel-btn", "n_clicks")],
        prevent_initial_call=True,
    )
    def hide_delete_modal(n_clicks):
        if not n_clicks:
            raise exceptions.PreventUpdate
        return {"display": "none"}, []

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("submissions", "selectedRows", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
            Output("delete-confirm-modal", "style", allow_duplicate=True),
            Output("current-submission", "data", allow_duplicate=True),
        ],
        [Input("delete-confirm-btn", "n_clicks")],
        [
            State("pending-delete-ids", "data"),
            State("dashboard-user", "data"),
        ],
        prevent_initial_call=True,
    )
    def handle_confirmed_delete(n_clicks, selected_ids, state_user):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                user_id = user.id
        except AuthenticationError:
            raise exceptions.PreventUpdate

        deleted_count = 0
        errors = []
        for submission_id in selected_ids:
            safe_sub_id = os.path.basename(str(submission_id))
            if safe_sub_id != str(submission_id):
                errors.append(str(submission_id))
                continue
            try:
                delete_submission(safe_sub_id, user_id)
                to_move = os.path.join(UPLOAD_DIRECTORY, safe_sub_id)
                destination = os.path.join(
                    ARCHIVE_DIRECTORY,
                    safe_sub_id + "." + datetime.now().isoformat(),
                )
                if os.path.isdir(to_move):
                    shutil.move(to_move, destination)
                deleted_count += 1
            except Exception as e:
                log.error(f"Error deleting submission {submission_id}: {e}")
                errors.append(str(submission_id))

        if errors and deleted_count == 0:
            n = html.Div(
                f"❌ Failed to delete: {', '.join(errors)}",
                style={
                    "backgroundColor": "rgba(255, 107, 107, 0.1)",
                    "border": "1px solid rgba(255, 107, 107, 0.3)",
                    "borderRadius": "4px",
                    "color": "#ff6b6b",
                    "padding": "10px 14px",
                    "fontSize": "13px",
                    "marginBottom": "10px",
                },
            )
        else:
            n = html.Div(
                f"✅ Successfully deleted {deleted_count} submission{'s' if deleted_count != 1 else ''}",
                style={
                    "backgroundColor": "rgba(56, 217, 169, 0.1)",
                    "border": "1px solid rgba(56, 217, 169, 0.3)",
                    "borderRadius": "4px",
                    "color": "#38d9a9",
                    "padding": "10px 14px",
                    "fontSize": "13px",
                    "marginBottom": "10px",
                },
            )

        df = get_submissions_with_file_lists(user_id, metadata_url)
        df = df.sort_values(by="date_created", ascending=False)
        submissions_visibility = HIDDEN_BLOCK if df.empty else VISIBLE_BLOCK

        return (
            df.to_dict("records"),
            submissions_visibility,
            [],
            [n],
            {"display": "none"},
            None,
        )

    @app.callback(
        [Output("submissions", "selectedRows", allow_duplicate=True)],
        [Input("cancel-selection-btn", "n_clicks")],
        prevent_initial_call=True,
    )
    def handle_cancel_selection(n_clicks):
        if not n_clicks:
            raise exceptions.PreventUpdate
        return [[]]

    @app.callback(
        [
            Output("past-submissions", "style", allow_duplicate=True),
            Output("files", "options", allow_duplicate=True),
            Output("files", "value", allow_duplicate=True),
            Output("preview-card", "style", allow_duplicate=True),
            Output("preview-plots", "children", allow_duplicate=True),
        ],
        [Input("file-click-store", "data")],
        [
            State("dashboard-user", "data"),
            State("submissions", "rowData"),
        ],
        prevent_initial_call=True,
    )
    def handel_data_file_click(in_file_clicked, state_user, state_row_data):
        log.debug("[handel_data_file_click] entering callback")
        if not in_file_clicked: