"""
Callback for file upload and deletion with server-side ownership checks.
"""
import json as json_lib
import os
import uuid
from pathlib import Path

import dash_design_kit as ddk
from dash import ALL, Input, Output, State, callback_context, exceptions, html, no_update
from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import (
    UPLOAD_DIRECTORY,
    VISIBLE_BLOCK,
    metadata_url,
    postgres_engine,
)
from portal_core.models.metadata import FileCategory
from portal_core.utils import (
    _normalize_upload,
    app_logger as log,
    create_file_list_from_dataframe,
    delete_file,
    file_exists,
    get_data_files,
    get_submissions_with_file_lists,
    insert_file,
)
from portal_core.utils.auth_utils import (
    AuthenticationError,
    SubmissionAccessError,
    get_or_create_current_user,
    require_submission_access,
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
    def update_data_upload_contents(
        data_contents, data_filenames, current_submission, current_user
    ):
        if data_contents is None or data_filenames is None or not current_submission:
            return [no_update] * 8

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                dashboard_user = {"id": user.id, "email": user.email}
                require_submission_access(
                    session, current_submission, user, require_editable=False
                )
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            n = ddk.Notification(
                title="Unauthorized",
                children=[html.P(str(exc))],
                user_dismiss=True,
                type="danger",
                timeout=5000,
                className="makewhite",
            )
            return [
                no_update,
                no_update,
                None,
                None,
                None,
                [n],
                no_update,
                no_update,
            ]

        category = FileCategory.DATA.value
        contents, names = _normalize_upload(data_contents, data_filenames)

        if not get_config().ALLOW_MULTIPLE_DATA_FILES:
            existing_files = get_data_files(current_submission, category)
            if not existing_files.empty or len(names) > 1:
                n = ddk.Notification(
                    title="Multiple Files Not Allowed",
                    children=[
                        html.P("A submission only allows a single primary data file."),
                        html.P(
                            "Please delete the existing file before uploading a replacement."
                        ),
                    ],
                    user_dismiss=True,
                    type="danger",
                    timeout=5000,
                    className="makewhite",
                )
                df_submissions = get_submissions_with_file_lists(
                    dashboard_user["id"], metadata_url
                )
                df_data = get_data_files(current_submission, category)
                data_files_list = create_file_list_from_dataframe(
                    df_data,
                    current_submission,
                    show_delete=True,
                    context="wizard",
                    empty_message="No data file uploaded yet",
                )
                return [
                    df_submissions.to_dict("records"),
                    VISIBLE_BLOCK,
                    None,
                    None,
                    None,
                    [n],
                    data_files_list,
                    no_update,
                ]

        Path(
            os.path.join(UPLOAD_DIRECTORY, os.path.basename(str(current_submission)))
        ).mkdir(parents=True, exist_ok=True)

        notifcations = []
        files_to_process = (
            names[:1] if not get_config().ALLOW_MULTIPLE_DATA_FILES else names
        )
        saved_any_new_file = False

        for idx, raw_filename in enumerate(files_to_process):
            filename = os.path.basename(str(raw_filename))
            content_type, _content_string = contents[idx].split(",")
            if not file_exists(current_submission, filename, category):
                insert_file(
                    current_submission,
                    filename,
                    content_type,
                    category,
                    user_or_id=dashboard_user["id"],
                )
                save_file_func(current_submission, contents[idx], filename)
                saved_any_new_file = True
            else:
                n = ddk.Notification(
                    title="File Exists",
                    children=[
                        html.P(
                            f"A {category} file named {filename} already exists in this submission."
                        ),
                        html.P(
                            "If you want to replace it, delete the existing file from the submission."
                        ),
                    ],
                    user_dismiss=True,
                    type="danger",
                    timeout=-1,
                    className="makewhite",
                )
                notifcations.append(n)

        df_submissions = get_submissions_with_file_lists(
            dashboard_user["id"], metadata_url
        )
        df_data = get_data_files(current_submission, category)

        data_file_list = create_file_list_from_dataframe(
            df_data,
            current_submission,
            show_delete=True,
            context="wizard",
            empty_message="No data files uploaded yet"
            if get_config().ALLOW_MULTIPLE_DATA_FILES
            else "No data file uploaded yet",
        )

        newly_updated_signal = (
            str(uuid.uuid4()) if saved_any_new_file else no_update
        )

        return [
            df_submissions.to_dict("records"),
            VISIBLE_BLOCK,
            None,
            None,
            None,
            notifcations,
            data_file_list,
            newly_updated_signal,
        ]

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
    def update_supplemental_upload(
        supp_contents, supp_names, current_submission, dashboard_user
    ):
        if supp_contents is None or not current_submission:
            return [no_update] * 7

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                dashboard_user = {"id": user.id, "email": user.email}
                require_submission_access(
                    session, current_submission, user, require_editable=False
                )
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            n = ddk.Notification(
                title="Unauthorized",
                children=[html.P(str(exc))],
                user_dismiss=True,
                type="danger",
                timeout=5000,
                className="makewhite",
            )
            return [no_update, no_update, None, None, None, [n], no_update]

        category = FileCategory.SUPPLEMENTAL.value
        contents, names = _normalize_upload(supp_contents, supp_names)

        Path(
            os.path.join(UPLOAD_DIRECTORY, os.path.basename(str(current_submission)))
        ).mkdir(parents=True, exist_ok=True)

        notifcations = []
        for idx, raw_filename in enumerate(names):
            filename = os.path.basename(str(raw_filename))
            content_type, _content_string = contents[idx].split(",")
            if not file_exists(current_submission, filename, category):
                insert_file(
                    current_submission,
                    filename