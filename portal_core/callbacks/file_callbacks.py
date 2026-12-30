"""Callbacks for file upload, malware scan polling, and deletion with ownership checks."""
import json as json_lib
import os
import uuid
from pathlib import Path

import dash_design_kit as ddk
from dash import ALL, Input, Output, State, callback_context, exceptions, html, no_update
from sqlalchemy import select
from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import UPLOAD_DIRECTORY, VISIBLE_BLOCK, metadata_url, postgres_engine
from portal_core.models.metadata import File, FileCategory, FileScanStatus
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

_ACTIVE_SCAN_STATES = {
    FileScanStatus.PENDING_SCAN.value,
    FileScanStatus.SCANNING.value,
}


def _authorize_submission(submission_id: str) -> dict:
    with Session(postgres_engine) as session:
        user = get_or_create_current_user(session)
        require_submission_access(session, submission_id, user, require_editable=False)
        return {"id": user.id, "email": user.email}


def _enqueue_file_scan(file_id: int) -> None:
    import os
    import threading
    from portal_core.config_loader import get_config

    try:
        backend = get_config().SCANNER_BACKEND
    except RuntimeError:
        backend = (
            os.environ.get("SCANNER_BACKEND")
            or ("workspace" if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE" else "clamav")
        ).strip().lower()

    use_celery = os.environ.get("WORKSPACE_USE_CELERY", "").strip().lower() in ("1", "true", "yes")
    if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE" and backend == "workspace" and not use_celery:
        from portal_core.tasks import run_file_scan
        from portal_core.utils.logger import app_logger as log

        log.info(
            "[_enqueue_file_scan] Running local Workspace scan for file_id=%s",
            int(file_id),
        )
        threading.Thread(
            target=run_file_scan,
            args=(int(file_id),),
            daemon=True,
            name=f"workspace-scan-{int(file_id)}",
        ).start()
        return

    from portal_core.app_factory import celery_app
    from portal_core.tasks import register_portal_core_tasks

    scan_task = register_portal_core_tasks(celery_app)
    scan_task.delay(int(file_id))


def _unauth_notice(exc: Exception):
    return ddk.Notification(
        title="Unauthorized",
        children=[html.P(str(exc))],
        user_dismiss=True,
        type="danger",
        timeout=5000,
        className="makewhite",
    )


def _dup_file_notice(category: str, filename: str):
    return ddk.Notification(
        title="File Exists",
        children=[
            html.P(f"A {category} file named {filename} already exists in this submission."),
            html.P("If you want to replace it, delete the existing file from the submission."),
        ],
        user_dismiss=True,
        type="danger",
        timeout=-1,
        className="makewhite",
    )


def register_file_callbacks(app, save_file_func, archive_file_func):
    """Register file upload, malware scan polling, and deletion callbacks."""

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
            Output("pending-file-scans-store", "data", allow_duplicate=True),
            Output("file-scan-poll-interval", "disabled", allow_duplicate=True),
            Output("data-parse-status", "children", allow_duplicate=True),
        ],
        Input("wizard-upload-data", "contents"),
        [
            State("wizard-upload-data", "filename"),
            State("current-submission", "data"),
            State("dashboard-user", "data"),
            State("pending-file-scans-store", "data"),
        ],
        prevent_initial_call=True,
    )
    def update_data_upload_contents(
        data_contents, data_filenames, current_submission, current_user, pending_scans
    ):
        if data_contents is None or data_filenames is None or not current_submission:
            return [no_update] * 11

        try:
            dashboard_user = _authorize_submission(current_submission)
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            return [
                no_update, no_update, None, None, None,
                [_unauth_notice(exc)], no_update, no_update, no_update, no_update, no_update,
            ]

        category = FileCategory.DATA.value
        contents, names = _normalize_upload(data_contents, data_filenames)
        empty_msg = (
            "No data files uploaded yet"
            if get_config().ALLOW_MULTIPLE_DATA_FILES
            else "No data file uploaded yet"
        )

        notifications = []
        replaced_ids = set()
        if not get_config().ALLOW_MULTIPLE_DATA_FILES:
            existing_files = get_data_files(current_submission, category)
            if len(names) > 1:
                n = ddk.Notification(
                    title="Multiple Files Not Allowed",
                    children=[
                        html.P("A submission only allows a single primary data file."),
                        html.P("Please upload one replacement file at a time."),
                    ],
                    user_dismiss=True,
                    type="danger",
                    timeout=5000,
                    className="makewhite",
                )
                df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
                file_list = create_file_list_from_dataframe(
                    existing_files,
                    current_submission,
                    show_delete=True,
                    context="wizard",
                    empty_message="No data file uploaded yet",
                )
                return [
                    df_sub.to_dict("records"), VISIBLE_BLOCK, None, None, None,
                    [n], file_list, no_update, no_update, no_update, no_update,
                ]

            if not existing_files.empty:
                new_filename = os.path.basename(str(names[0]))
                for _, old_row in existing_files.iterrows():
                    old_filename = os.path.basename(str(old_row["filename"]))
                    replaced_ids.add(int(old_row["id"]))
                    delete_file(old_row["id"], user_or_id=dashboard_user["id"])
                    archive_file_func(old_filename, dashboard_user, current_submission)
                    notifications.append(
                        ddk.Notification(
                            title="Data File Replaced",
                            children=[html.P(f"Replaced {old_filename} with {new_filename}.")],
                            user_dismiss=True,
                            type="info",
                            timeout=4000,
                            className="makewhite",
                        )
                    )

                generated_dir = (
                    Path(UPLOAD_DIRECTORY)
                    / os.path.basename(str(current_submission))
                    / "generated"
                )
                if generated_dir.is_dir():
                    for stale_file in generated_dir.iterdir():
                        if stale_file.is_file():
                            stale_file.unlink(missing_ok=True)

        next_pending = [
            item
            for item in (pending_scans or [])
            if int(item.get("file_id", -1)) not in replaced_ids
        ]
        files_to_process = names[:1] if not get_config().ALLOW_MULTIPLE_DATA_FILES else names
        queued_any = False

        for idx, raw_name in enumerate(files_to_process):
            filename = os.path.basename(str(raw_name))
            content_type, _ = contents[idx].split(",", 1)
            if not file_exists(current_submission, filename, category):
                size_bytes = save_file_func(current_submission, contents[idx], filename)
                new_file_id = insert_file(
                    current_submission,
                    filename,
                    content_type,
                    category,
                    user_or_id=dashboard_user["id"],
                    scan_status=FileScanStatus.PENDING_SCAN.value,
                    size_bytes=size_bytes,
                )
                _enqueue_file_scan(new_file_id)
                next_pending.append(
                    {
                        "file_id": new_file_id,
                        "submission_id": str(current_submission),
                        "category": category,
                        "filename": filename,
                    }
                )
                queued_any = True
            else:
                notifications.append(_dup_file_notice(category, filename))

        df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        file_list = create_file_list_from_dataframe(
            get_data_files(current_submission, category),
            current_submission,
            show_delete=True,
            context="wizard",
            empty_message=empty_msg,
        )
        scan_banner = (
            html.Div(
                [
                    html.Span(
                        style={
                            "display": "inline-block",
                            "width": "11px",
                            "height": "11px",
                            "border": "2px solid rgba(247, 180, 79, 0.3)",
                            "borderTopColor": "#f7b44f",
                            "borderRadius": "50%",
                            "marginRight": "8px",
                            "flexShrink": "0",
                            "animation": "portal-spin 0.8s linear infinite",
                        }
                    ),
                    html.Span(
                        "Running security scan on uploaded file before parsing metadata…"
                    ),
                ],
                style={
                    "display": "inline-flex",
                    "alignItems": "center",
                    "color": "#f7b44f",
                    "fontSize": "12px",
                    "marginTop": "8px",
                },
            )
            if queued_any
            else no_update
        )
        # Hold off newly-uploaded-data-file until poll_pending_file_scans sees scan_status == 'clean'
        return [
            df_sub.to_dict("records"),
            VISIBLE_BLOCK,
            None,
            None,
            None,
            notifications,
            file_list,
            no_update,
            next_pending,
            not bool(next_pending),
            scan_banner,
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
            Output("pending-file-scans-store", "data", allow_duplicate=True),
            Output("file-scan-poll-interval", "disabled", allow_duplicate=True),
        ],
        Input("wizard-upload-supplemental", "contents"),
        [
            State("wizard-upload-supplemental", "filename"),
            State("current-submission", "data"),
            State("dashboard-user", "data"),
            State("pending-file-scans-store", "data"),
        ],
        prevent_initial_call=True,
    )
    def update_supplemental_upload(
        supp_contents, supp_names, current_submission, dashboard_user, pending_scans
    ):
        if supp_contents is None or not current_submission:
            return [no_update] * 9

        try:
            dashboard_user = _authorize_submission(current_submission)
        except (AuthenticationError, SubmissionAccessError, LookupError) as exc:
            return [
                no_update, no_update, None, None, None,
                [_unauth_notice(exc)], no_update, no_update, no_update,
            ]

        category = FileCategory.SUPPLEMENTAL.value
        contents, names = _normalize_upload(supp_contents, supp_names)
        notifications = []
        next_pending = list(pending_scans or [])

        for idx, raw_name in enumerate(names):
            filename = os.path.basename(str(raw_name))
            content_type, _ = contents[idx].split(",", 1)
            if not file_exists(current_submission, filename, category):
                size_bytes = save_file_func(current_submission, contents[idx], filename)
                new_file_id = insert_file(
                    current_submission,
                    filename,
                    content_type,
                    category,
                    user_or_id=dashboard_user["id"],
                    scan_status=FileScanStatus.PENDING_SCAN.value,
                    size_bytes=size_bytes,
                )
                _enqueue_file_scan(new_file_id)
                next_pending.append(
                    {
                        "file_id": new_file_id,
                        "submission_id": str(current_submission),
                        "category": category,
                        "filename": filename,
                    }
                )
            else:
                notifications.append(_dup_file_notice(category, filename))

        df_sub = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        supp_list = create_file_list_from_dataframe(
            get_data_files(current_submission, category),
            current_submission,
            show_delete=True,
            context="wizard",
            empty_message="No supplemental files uploaded yet",
        )
        return [
            df_sub.to_dict("records"),
            VISIBLE_BLOCK,
            None,
            None,
            None,
            notifications,
            supp_list,
            next_pending,
            not bool(next_pending),
        ]

    @app.callback(
        [
            Output("pending-file-scans-store", "data", allow_duplicate=True),
            Output("file-scan-poll-interval", "disabled", allow_duplicate=True),
            Output("wizard-file-list", "children", allow_duplicate=True),
            Output("wizard-supplemental-list", "children", allow_duplicate=True),
            Output("newly-uploaded-data-file", "data", allow_duplicate=True),
            Output("notifications", "children", allow_duplicate=True),
            Output("submissions", "rowData", allow_duplicate=True),
            Output("data-parse-status", "children", allow_duplicate=True),
        ],
        Input("file-scan-poll-interval", "n_intervals"),
        [
            State("pending-file-scans-store", "data"),
            State("current-submission", "data"),
        ],
        prevent_initial_call=True,
    )
    def poll_pending_file_scans(n_intervals, pending_scans, current_submission):
        if not pending_scans:
            return [[], True, no_update, no_update, no_update, no_update, no_update, no_update]

        tracked_ids = [int(item["file_id"]) for item in pending_scans if item.get("file_id")]
        if not tracked_ids:
            return [[], True, no_update, no_update, no_update, no_update, no_update, no_update]

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                user_id = user.id
                rows = (
                    session.execute(select(File).where(File.id.in_(tracked_ids)))
                    .scalars()
                    .all()
                )
                row_by_id = {}
                for r in rows:
                    try:
                        require_submission_access(
                            session, str(r.submission_id), user, require_editable=False
                        )
                        row_by_id[int(r.id)] = {
                            "id": int(r.id),
                            "submission_id": str(r.submission_id),
                            "filename": str(r.filename),
                            "category": str(r.category),
                            "scan_status": str(r.scan_status),
                            "scan_detail": r.scan_detail,
                        }
                    except (SubmissionAccessError, LookupError):
                        continue
        except AuthenticationError:
            raise exceptions.PreventUpdate

        still_pending = []
        completed = []
        for item in pending_scans:
            fid = int(item["file_id"])
            db_info = row_by_id.get(fid)
            if db_info is None:
                # File was deleted while scan was queued
                continue
            if db_info["scan_status"] in _ACTIVE_SCAN_STATES:
                still_pending.append(item)
            else:
                completed.append(db_info)

        if not completed and len(still_pending) == len(pending_scans):
            raise exceptions.PreventUpdate

        alerts = []
        trigger_parse_for_current = False
        blocked_data_msg = no_update

        for info in completed:
            status = info["scan_status"]
            fname = info["filename"]
            is_current_sub = current_submission and str(info["submission_id"]) == str(
                current_submission
            )
            if status == FileScanStatus.CLEAN.value:
                if is_current_sub and info["category"] == FileCategory.DATA.value:
                    trigger_parse_for_current = True
            elif status == FileScanStatus.QUARANTINED.value:
                alerts.append(
                    ddk.Notification(
                        title="Security Alert: File Quarantined",
                        children=[
                            html.P(
                                f"'{fname}' failed malware scanning and was isolated in quarantine."
                            ),
                            html.P(info.get("scan_detail") or "Threat signature detected."),
                        ],
                        user_dismiss=True,
                        type="danger",
                        timeout=-1,
                        className="makewhite",
                    )
                )
                if is_current_sub and info["category"] == FileCategory.DATA.value:
                    blocked_data_msg = html.Div(
                        f"🛡️ '{fname}' was quarantined by malware scanning — metadata parsing blocked.",
                        style={
                            "color": "#ff6b6b",
                            "fontSize": "12px",
                            "marginTop": "8px",
                            "fontWeight": "bold",
                        },
                    )
            else:
                alerts.append(
                    ddk.Notification(
                        title="Malware Scan Error",
                        children=[
                            html.P(f"Could not verify '{fname}' ({info.get('scan_detail') or status})."),
                        ],
                        user_dismiss=True,
                        type="danger",
                        timeout=8000,
                        className="makewhite",
                    )
                )
                if is_current_sub and info["category"] == FileCategory.DATA.value:
                    blocked_data_msg = html.Div(
                        f"⚠️ Malware scan failed for '{fname}' — metadata parsing blocked.",
                        style={"color": "#ff8787", "fontSize": "12px", "marginTop": "8px"},
                    )

        data_list_out = no_update
        supp_list_out = no_update
        if current_submission:
            empty_msg = (
                "No data files uploaded yet"
                if get_config().ALLOW_MULTIPLE_DATA_FILES
                else "No data file uploaded yet"
            )
            data_list_out = create_file_list_from_dataframe(
                get_data_files(current_submission, FileCategory.DATA.value),
                current_submission,
                show_delete=True,
                context="wizard",
                empty_message=empty_msg,
            )
            supp_list_out = create_file_list_from_dataframe(
                get_data_files(current_submission, FileCategory.SUPPLEMENTAL.value),
                current_submission,
                show_delete=True,
                context="wizard",
                empty_message="No supplemental files uploaded yet",
            )

        parse_signal = str(uuid.uuid4()) if trigger_parse_for_current else no_update
        if trigger_parse_for_current:
            blocked_data_msg = ""

        df_sub = get_submissions_with_file_lists(user_id, metadata_url)
        notif_out = alerts if alerts else no_update

        return [
            still_pending,
            not bool(still_pending),
            data_list_out,
            supp_list_out,
            parse_signal,
            notif_out,
            df_sub.to_dict("records"),
            blocked_data_msg,
        ]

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
        if (
            not state_current_submission
            or not wizard_delete_clicks
            or not any(c and c > 0 for c in wizard_delete_clicks)
        ):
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
                    filename, category = (
                        os.path.basename(str(row["filename"])),
                        FileCategory.SUPPLEMENTAL.value,
                    )
                    break
        if not filename:
            return [no_update] * 3

        log.debug(f"[delete_data_file] Deleting {category} file: {filename}")
        delete_file(file_id, user_or_id=dashboard_user["id"])
        archive_file_func(filename, dashboard_user, state_current_submission)

        empty_msg = (
            "No data files uploaded yet"
            if get_config().ALLOW_MULTIPLE_DATA_FILES
            else "No data file uploaded yet"
        )
        data_list = create_file_list_from_dataframe(
            get_data_files(state_current_submission, "data"),
            state_current_submission,
            show_delete=True,
            context="wizard",
            empty_message=empty_msg,
        )
        supp_list = create_file_list_from_dataframe(
            get_data_files(state_current_submission, "supplemental"),
            state_current_submission,
            show_delete=True,
            context="wizard",
            empty_message="No supplemental files uploaded yet",
        )
        dfs = get_submissions_with_file_lists(dashboard_user["id"], metadata_url)
        return [dfs.to_dict("records"), data_list, supp_list]