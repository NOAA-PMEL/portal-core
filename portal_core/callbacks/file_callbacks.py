"""Callback for file upload and deletion with server-side ownership checks."""
import json as json_lib
import os
import uuid
from pathlib import Path

import dash_design_kit as ddk
from dash import ALL, Input, Output, State, callback_context, exceptions, html, no_update
from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import UPLOAD_DIRECTORY, VISIBLE_BLOCK, metadata_url, postgres_engine
from portal_core.models.metadata import FileCategory
from portal_core.utils import (
    _normalize_upload, app_logger as log, create_file_list_from_dataframe,
    delete_file, file_exists, get_data_files, get_submissions_with_file_lists, insert_file,
)
from portal_core.utils.auth_utils import (
    AuthenticationError, SubmissionAccessError,
    get_or_create_current_user, require_submission_access,
)


def _authorize_submission(submission_id: str) -> dict:
    with Session(postgres_engine) as session:
        user = get_or_create_current_user(session)
        require_submission_access(session, submission_id, user, require_editable=False)
        return {"id": user.id, "email": user.email}


def _unauth_notice(exc: Exception):
    return ddk.Notification(
        title="Unauthorized", children=[html.P(str(exc))],
        user_dismiss=True, type="danger", timeout=5000, className="makewhite",
    )


def _dup_file_notice(category: str, filename: str):
    return ddk.Notification(
        title="File Exists",
        children=[
            html.P(f"A {category} file named {filename} already exists in this submission."),
            html.P("If you want to replace it, delete the existing file from the submission."),
        ],
        user_dismiss=True, type="danger", timeout=-1, className="makewhite",
    )


def register_file_callbacks(app, save_file_func, archive_file_func):
    """Register file-related callbacks."""

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("wizard-upload-data", "filename"),
            Output("wizard-upload-data", "contents"),
            Output("wizard-upload-data", "last_modified"),
            Output("notifications", "children"),
            Output("wizard-file-list", "children"),
            Output("newly-uploaded-data-file", "data"),
        ],
        Input("wizard-upload-data", "contents"),
        [
            State("wizard-upload-data", "filename"),
            State("current-submission", "data"),
            State("dashboard-user", "data"),
        ],
        prevent_initial_call=True,
    )
    def update_data_upload_contents(data_contents, data_filenames, current_submission, current_user):
        if data_contents is None or data_filenames is None or not current_submission:
            return [no_update] * 8

        try:
            dashboard_user = _authorize_submission(current_submission)
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            return [no_update, no_update, None, None, None, [_unauth_notice(exc)], no_update, no_update]

        category = FileCategory.DATA.value
        contents, names = _normalize_upload(data_contents, data_filenames)
        empty_msg = "No data files uploaded yet" if get_config().ALLOW_MULTIPLE_DATA_FILES else "No data file uploaded yet"

        notifications = []
        if not get_config().ALLOW_MULTIPLE_DATA_FILES:
            existing_files = get_data_files(current_submission, category)
            if len(names) > 1:
                n = ddk.Notification(
                    title="Multiple Files Not Allowed",
                    children=[
                        html.P("A submission only allows a single primary data file."),
                        html.P("Please upload one replacement file at a time."),
                    ],
                    user_dismiss=True, type="danger", timeout=5000, className="makewhite",
                )
                df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
                file_list = create_file_list_from_dataframe(
                    existing_files, current_submission, show_delete=True, context="wizard", empty_message="No data file uploaded yet",
                )
                return [df_sub.to_dict("records"), VISIBLE_BLOCK, None, None, None, [n], file_list, no_update]

            if not existing_files.empty:
                new_filename = os.path.basename(str(names[0]))
                for _, old_row in existing_files.iterrows():
                    old_filename = os.path.basename(str(old_row["filename"]))
                    delete_file(old_row["id"], user_or_id=dashboard_user["id"])
                    archive_file_func(old_filename, dashboard_user, current_submission)
                    notifications.append(
                        ddk.Notification(
                            title="Data File Replaced",
                            children=[html.P(f"Replaced {old_filename} with {new_filename}.")],
                            user_dismiss=True, type="info", timeout=4000, className="makewhite",
                        )
                    )

                generated_dir = Path(UPLOAD_DIRECTORY) / os.path.basename(str(current_submission)) / "generated"
                if generated_dir.is_dir():
                    for stale_file in generated_dir.iterdir():
                        if stale_file.is_file():
                            stale_file.unlink(missing_ok=True)

        Path(os.path.join(UPLOAD_DIRECTORY, os.path.basename(str(current_submission)))).mkdir(parents=True, exist_ok=True)
        notifications = []
        files_to_process = names[:1] if not get_config().ALLOW_MULTIPLE_DATA_FILES else names
        saved_any_new_file = False

        for idx, raw_name in enumerate(files_to_process):
            filename = os.path.basename(str(raw_name))
            content_type, _ = contents[idx].split(",")
            if not file_exists(current_submission, filename, category):
                insert_file(current_submission, filename, content_type, category, user_or_id=dashboard_user["id"])
                save_file_func(current_submission, contents[idx], filename)
                saved_any_new_file = True
            else:
                notifications.append(_dup_file_notice(category, filename))

        df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        file_list = create_file_list_from_dataframe(
            get_data_files(current_submission, category), current_submission,
            show_delete=True, context="wizard", empty_message=empty_msg,
        )
        signal = str(uuid.uuid4()) if saved_any_new_file else no_update
        return [df_sub.to_dict("records"), VISIBLE_BLOCK, None, None, None, notifications, file_list, signal]

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("wizard-upload-supplemental", "filename"),
            Output("wizard-upload-supplemental", "contents"),
            Output("wizard-upload-supplemental", "last_modified"),
            Output("notifications", "children", allow_duplicate=True),
            Output("wizard-supplemental-list", "children"),
        ],
        Input("wizard-upload-supplemental", "contents"),
        [
            State("wizard-upload-supplemental", "filename"),
            State("current-submission", "data"),
            State("dashboard-user", "data"),
        ],
        prevent_initial_call=True,
    )
    def update_supplemental_upload(supp_contents, supp_names, current_submission, dashboard_user):
        if supp_contents is None or not current_submission:
            return [no_update] * 7

        try:
            dashboard_user = _authorize_submission(current_submission)
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            return [no_update, no_update, None, None, None, [_unauth_notice(exc)], no_update]

        category = FileCategory.SUPPLEMENTAL.value
        contents, names = _normalize_upload(supp_contents, supp_names)
        Path(os.path.join(UPLOAD_DIRECTORY, os.path.basename(str(current_submission)))).mkdir(parents=True, exist_ok=True)
        notifications = []

        for idx, raw_name in enumerate(names):
            filename = os.path.basename(str(raw_name))
            content_type, _ = contents[idx].split(",")
            if not file_exists(current_submission, filename, category):
                insert_file(current_submission, filename, content_type, category, user_or_id=dashboard_user["id"])
                save_file_func(current_submission, contents[idx], filename)
            else:
                notifications.append(_dup_file_notice(category, filename))

        df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        supp_list = create_file_list_from_dataframe(
            get_data_files(current_submission, category), current_submission,
            show_delete=True, context="wizard", empty_message="No supplemental files uploaded yet",
        )
        return [df_sub.to_dict("records"), VISIBLE_BLOCK, None, None, None, notifications, supp_list]

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("wizard-file-list", "children", allow_duplicate=True),
            Output("wizard-supplemental-list", "children", allow_duplicate=True),
        ],
        [Input({"type": "wizard-delete-file", "index": ALL}, "n_clicks")],
        [State("current-submission", "data"), State("dashboard-user", "data")],
        prevent_initial_call=True,
    )
    def delete_data_file(wizard_delete_clicks, state_current_submission, state_user):
        if not state_current_submission or not wizard_delete_clicks or not any(c and c > 0 for c in wizard_delete_clicks):
            return [no_update] * 3

        ctx = callback_context
        if not ctx.triggered:
            return [no_update] * 3
        trigger_id = ctx.triggered[0]["prop_id"].split(".")[0]
        if "wizard-delete-file" not in trigger_id:
            return [no_update] * 3

        try:
            dashboard_user = _authorize_submission(state_current_submission)
        except (AuthenticationError, SubmissionAccessError, LookupError):
            raise exceptions.PreventUpdate

        file_id = json_lib.loads(trigger_id)["index"]
        df_data = get_data_files(state_current_submission, "data")
        df_supp = get_data_files(state_current_submission, "supplemental")

        filename, category = None, None
        for _, row in df_data.iterrows():
            if row["id"] == file_id:
                filename, category = os.path.basename(str(row["filename"])), FileCategory.DATA.value
                break
        if not filename:
            for _, row in df_supp.iterrows():
                if row["id"] == file_id:
                    filename, category = os.path.basename(str(row["filename"])), FileCategory.SUPPLEMENTAL.value
                    break
        if not filename:
            return [no_update] * 3

        log.debug(f"[delete_data_file] Deleting {category} file: {filename}")
        delete_file(file_id, user_or_id=dashboard_user["id"])
        archive_file_func(filename, dashboard_user, state_current_submission)

        empty_msg = "No data files uploaded yet" if get_config().ALLOW_MULTIPLE_DATA_FILES else "No data file uploaded yet"
        data_list = create_file_list_from_dataframe(
            get_data_files(state_current_submission, "data"), state_current_submission,
            show_delete=True, context="wizard", empty_message=empty_msg,
        )
        supp_list = create_file_list_from_dataframe(
            get_data_files(state_current_submission, "supplemental"), state_current_submission,
            show_delete=True, context="wizard", empty_message="No supplemental files uploaded yet",
        )
        dfs = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        return [dfs.to_dict("records"), data_list, supp_list]