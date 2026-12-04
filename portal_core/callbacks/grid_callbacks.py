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
            return [no_update] * 5

        filename = in_file_clicked.get("filename")
        submission_id = in_file_clicked.get("db_id")
        if not submission_id:
            return [no_update] * 5

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                require_submission_access(
                    session, submission_id, user, require_editable=False
                )
        except (AuthenticationError, SubmissionAccessError, LookupError):
            return [no_update] * 5

        safe_sub_id = os.path.basename(str(submission_id))
        file_value = None
        files = get_data_files(safe_sub_id, "data")
        if len(files) > 0:
            file_options = []
            for file in files["filename"]:
                safe_file = os.path.basename(str(file))
                file_path = f"{UPLOAD_DIRECTORY}/{safe_sub_id}/{safe_file}"
                file_options.append({"label": safe_file, "value": file_path})
                if filename == file:
                    file_value = file_path
            if not file_value:
                file_value = file_options[0]["value"]

            return [
                HIDDEN_BLOCK,
                file_options,
                file_value,
                VISIBLE_BLOCK,
                [],
            ]
        return [no_update] * 5

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
        ],
        [Input("archive-click-store", "data")],
        [
            State("dashboard-user", "data"),
            State("submissions", "rowData"),
        ],
        prevent_initial_call=True,
    )
    def handle_archive_click(in_clicked_row, state_user, state_row_data):
        log.debug("[handle_archive_click] entering callback")
        if not in_clicked_row:
            return [no_update, no_update]

        submission_id = in_clicked_row.get("db_id")
        if not submission_id:
            return [no_update, no_update]

        session = Session(postgres_engine)
        try:
            user = get_or_create_current_user(session)
            user_id = user.id
            du = user.email.replace("@", "_at_")
            submission = require_submission_access(
                session, submission_id, user, require_editable=False
            )

            files = get_data_files(submission_id, "data")
            if len(files) == 0:
                n = html.Div(
                    "⚠️ Data file required",
                    style={
                        "backgroundColor": "rgba(252, 211, 77, 0.15)",
                        "border": "1px solid rgba(252, 211, 77, 0.4)",
                        "borderRadius": "4px",
                        "color": "#d97706",
                        "padding": "10px 14px",
                        "fontSize": "13px",
                        "marginBottom": "10px",
                        "fontWeight": "500",
                    },
                )
                return [no_update, [n]]

            submission.date_submitted_to_ncei = datetime.now()
            submission.submitted_to_ncei = True
            session.add(submission)

            adapter = TypeAdapter(SubmissionSchema)
            if submission.oads_metadata is not None:
                submission_schema = adapter.validate_python(submission)
            else:
                session.rollback()
                n = html.Div(
                    "⚠️ Metadata record required",
                    style={
                        "backgroundColor": "rgba(252, 211, 77, 0.15)",
                        "border": "1px solid rgba(252, 211, 77, 0.4)",
                        "borderRadius": "4px",
                        "color": "#d97706",
                        "padding": "10px 14px",
                        "fontSize": "13px",
                        "marginBottom": "10px",
                        "fontWeight": "500",
                    },
                )
                return [no_update, [n]]

            submission_json = os.path.join(
                UPLOAD_DIRECTORY, str(submission.id), "submission.json"
            )
            with open(submission_json, "w") as f:
                f.write(
                    json.dumps(
                        submission_schema, default=pydantic_encoder, indent=4
                    )
                )

            contact = f"{submission.oads_metadata.data_submitter[0].first_name} {submission.oads_metadata.data_submitter[0].last_name}"
            ds = submission.oads_metadata.data_submitter[
                0
            ].contact_information.email.replace("@", "_at_")

            bag_dir = os.path.join(BAG_DIRECTORY, f"bag_{submission.id}")
            tar_dir = os.path.join(TAR_DIRECTORY, f"bag_{submission.id}")
            submission_dir = os.path.join(UPLOAD_DIRECTORY, str(submission.id))

            if os.path.exists(bag_dir):
                shutil.rmtree(bag_dir)
            if os.path.exists(tar_dir):
                shutil.rmtree(tar_dir)
            Path(bag_dir).mkdir(parents=True, exist_ok=True)
            Path(tar_dir).mkdir(parents=True, exist_ok=True)

            copy_tree(submission_dir, bag_dir)
            bagit.make_bag(bag_dir, {"Contact-Name": contact})

            bag_tar = os.path.join(tar_dir, "bag")
            shutil.make_archive(bag_tar, "tar", bag_dir)

            hash_val = sha256sum_func(bag_tar + ".tar")
            with open(bag_tar + ".sha", "w") as s:
                s.write(hash_val)

            lsftp.send_bag(bag_tar + ".sha", du, ds, submission.id)
            lsftp.send_bag(bag_tar + ".tar", du, ds, submission.id)

            session.commit()
            df = get_submissions_with_file_lists(user_id, metadata_url)
            df = df.sort_values(by="date_created", ascending=False)
            n = html.Div(
                "✅ Submission Successful",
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
            return [df.to_dict("records"), [n]]

        except Exception as e:
            session.rollback()
            n = ddk.Notification(
                title="Error", children=[html.P(str(e))], type="danger"
            )
            return [no_update, [n]]
        finally:
            session.close()

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("submissions", "selectedRows", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
            Output("clone-confirm-modal", "style", allow_duplicate=True),
            Output("pending-clone-ids", "data", allow_duplicate=True),
            Output("new-submission-ids", "data", allow_duplicate=True),
        ],
        [Input("clone-confirm-btn", "n_clicks")],
        [
            State("pending-clone-ids", "data"),
            State("dashboard-user", "data"),
        ],
        prevent_initial_call=True,
    )
    def handle_confirmed_clone(n_clicks, pending_ids, state_user):
        if not n_clicks or not pending_ids:
            raise exceptions.PreventUpdate

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                user_id = user.id
        except AuthenticationError:
            raise exceptions.PreventUpdate

        cloned_count = 0
        errors = []
        actual_new_ids = []

        for submission_id in pending_ids:
            try:
                created_id = clone_submission(submission_id, user_id, portal)
                actual_new_ids.append(str(created_id))
                cloned_count += 1
            except Exception as e:
                log.error(f"Error cloning submission {submission_id}: {e}")
                errors.append(str(submission_id))

        if errors:
            n = html.Div(
                f"❌ Failed to clone: {', '.join(errors)}",
                style={
                    "backgroundColor": "rgba(255, 107, 107, 0.1)",
                    "border": "1px solid rgba(255, 107, 107, 0.3)",
                    "borderRadius": "4px",
                    "color": "#ff6b6b",
                    "padding": "10px 14px",
                    "fontSize": "13px",
                    "marginBottom": "10px",
                    "fontWeight": "500",
                },
            )
        else:
            n = html.Div(
                f"✅ Successfully cloned {cloned_count} submission{'s' if cloned_count != 1 else ''}. Clone(s) have been created as new submissions.",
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
        if actual_new_ids:
            new_rows = df[df["id"].astype(str).isin(actual_new_ids)]
            old_rows = df[~df["id"].astype(str).isin(actual_new_ids)]
            df = pd.concat([new_rows, old_rows], ignore_index=True)

        if not df.empty:
            df["is_new"] = df["id"].astype(str).isin(actual_new_ids)
        else:
            df["is_new"] = False

        submissions_visibility = HIDDEN_BLOCK if df.empty else VISIBLE_BLOCK

        return (
            df.to_dict("records"),
            submissions_visibility,
            [],
            [n],
            {"display": "none"},
            [],
            actual_new_ids,
        )