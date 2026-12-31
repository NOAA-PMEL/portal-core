"""Callback for grid interactions (cell clicks, submissions grid)."""
import json
import os
import shutil
from datetime import datetime
from distutils.dir_util import copy_tree
from pathlib import Path
from collections.abc import Mapping

import bagit
import dash_design_kit as ddk
import pandas as pd
from dash import Input, Output, State, exceptions, html, no_update, ctx, ALL
from pydantic import TypeAdapter
from pydantic.json import pydantic_encoder
from sqlalchemy import text
from sqlalchemy.orm import Session

import portal_core.sftp.local_sftp as lsftp
from portal_core.config_loader import get_config
from portal_core.constants import (
    ARCHIVE_DIRECTORY, BAG_DIRECTORY, HIDDEN_BLOCK, TAR_DIRECTORY,
    UPLOAD_DIRECTORY, VISIBLE_BLOCK, metadata_url, postgres_engine,
)
from portal_core.models.metadata import SubmissionSchema
from portal_core.sftp.transport import resolve_transport_settings
from portal_core.utils import (
    app_logger as log, clone_submission, delete_submission,
    get_data_files, get_submissions_with_file_lists,
)
from portal_core.utils.auth_utils import (
    AuthenticationError, SubmissionAccessError,
    get_or_create_current_user, require_submission_access,
)
from portal_core.utils.file_display_utils import build_banner

_SIDECAR_SUFFIXES = (".sha256", ".sha256sum", ".md5", ".sig")
_SIDECAR_NAMES = {"manifest.json", "sha256sum.txt", "checksums.txt"}


def register_grid_callbacks(app, sha256sum_func, portal):
    """Register grid interaction callbacks."""
    _banner = build_banner

    @app.callback(
        [Output("bulk-actions-bar", "style"), Output("selection-count", "children"), Output("selected-submissions", "data")],
        [Input("submissions", "selectedRows")],
        prevent_initial_call=True,
    )
    def handle_selection_change(selected_rows):
        if not selected_rows:
            return ({"display": "none"}, "", [])
        count = len(selected_rows)
        selected_ids = [row.get("id") for row in selected_rows if "id" in row]
        bar_style = {
            "display": "inline-flex",
            "alignItems": "center",
            "gap": "8px",
            "height": "36px",
            "boxSizing": "border-box",
            "padding": "0 4px 0 12px",
            "marginLeft": "4px",
            "borderLeft": "1px solid #383838",
            "marginBottom": "0",
            "flexShrink": 0,
        }
        return (bar_style, f"{count} submission{'s' if count != 1 else ''} selected", selected_ids)

    @app.callback(
        [Output("delete-confirm-modal", "style"), Output("delete-modal-message", "children"), Output("pending-delete-ids", "data")],
        [Input("bulk-delete-btn", "n_clicks")], [State("selected-submissions", "data")],
        prevent_initial_call=True,
    )
    def show_delete_modal(n_clicks, selected_ids):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate
        count = len(selected_ids)
        return ({"display": "block"}, f"Are you sure you want to delete {count} {'submission' if count == 1 else 'submissions'}?", selected_ids)

    @app.callback(
        [Output("clone-confirm-modal", "style"), Output("clone-modal-message", "children"), Output("pending-clone-ids", "data")],
        [Input("bulk-clone-btn", "n_clicks")], [State("selected-submissions", "data")],
        prevent_initial_call=True,
    )
    def show_clone_modal(n_clicks, selected_ids):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate
        count = len(selected_ids)
        msg = f"Full copies of {count} {'submission' if count == 1 else 'submissions'} will be created - including all metadata. DOIs will NOT be carried over. Clones will open as new drafts."
        return ({"display": "block"}, msg, selected_ids)

    @app.callback(
        [Output("clone-confirm-modal", "style", allow_duplicate=True), Output("pending-clone-ids", "data", allow_duplicate=True)],
        [Input("clone-cancel-btn", "n_clicks")], prevent_initial_call=True,
    )
    def hide_clone_modal(n_clicks):
        if not n_clicks:
            raise exceptions.PreventUpdate
        return {"display": "none"}, []

    @app.callback(
        [Output("delete-confirm-modal", "style", allow_duplicate=True), Output("pending-delete-ids", "data", allow_duplicate=True)],
        [Input("delete-cancel-btn", "n_clicks")], prevent_initial_call=True,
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
            Output("grid-notifications", "children", allow_duplicate=True),  # <-- was "notifications"
            Output("delete-confirm-modal", "style", allow_duplicate=True),
            Output("current-submission", "data", allow_duplicate=True),
        ],
        [Input("delete-confirm-btn", "n_clicks")],
        [State("pending-delete-ids", "data"), State("dashboard-user", "data")],
        prevent_initial_call=True,
    )
    def handle_confirmed_delete(n_clicks, selected_ids, state_user):
        if not n_clicks or not selected_ids:
            raise exceptions.PreventUpdate
        try:
            with Session(postgres_engine) as session:
                user_id = get_or_create_current_user(session).id
        except AuthenticationError:
            raise exceptions.PreventUpdate

        deleted_count, errors = 0, []
        for submission_id in selected_ids:
            safe_id = os.path.basename(str(submission_id))
            if safe_id != str(submission_id):
                errors.append(str(submission_id))
                continue
            try:
                delete_submission(safe_id, user_id)
                to_move = os.path.join(UPLOAD_DIRECTORY, safe_id)
                dest = os.path.join(ARCHIVE_DIRECTORY, f"{safe_id}.{datetime.now().isoformat()}")
                if os.path.isdir(to_move):
                    shutil.move(to_move, dest)
                deleted_count += 1
            except Exception as e:
                log.error(f"Error deleting submission {submission_id}: {e}")
                errors.append(str(submission_id))

        if errors and deleted_count == 0:
            n = _banner(f"❌ Failed to delete: {', '.join(errors)}", tone="error")
        else:
            n = _banner(
                f"✅ Successfully deleted {deleted_count} submission{'s' if deleted_count != 1 else ''}",
                tone="ok",
            )

        df = get_submissions_with_file_lists(user_id, metadata_url).sort_values(by="date_created", ascending=False)
        vis = VISIBLE_BLOCK
        return (df.to_dict("records"), vis, [], [n], {"display": "none"}, None)
        
    @app.callback(
        [Output("submissions", "selectedRows", allow_duplicate=True)],
        [Input("cancel-selection-btn", "n_clicks")], prevent_initial_call=True,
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
            Output("grid-notifications", "children", allow_duplicate=True),
        ],
        [Input("file-click-store", "data")],
        [State("dashboard-user", "data"), State("submissions", "rowData")],
        prevent_initial_call=True,
    )
    def handel_data_file_click(in_file_clicked, state_user, state_row_data):
        if not in_file_clicked or in_file_clicked.get("colId") == "supp_files":
            return [no_update] * 6
        filename = in_file_clicked.get("filename")
        submission_id = in_file_clicked.get("db_id")
        if not submission_id:
            return [no_update] * 6

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                require_submission_access(session, submission_id, user, require_editable=False)
        except (AuthenticationError, SubmissionAccessError, LookupError):
            return [no_update] * 6

        safe_sub_id = os.path.basename(str(submission_id))
        files = get_data_files(safe_sub_id, "data")
        if files.empty:
            return [no_update] * 6

        if "scan_status" in files.columns and filename:
            clicked_rows = files[files["filename"] == filename]
            if not clicked_rows.empty:
                status = str(clicked_rows.iloc[-1]["scan_status"] or "clean")
                if status in ("pending_scan", "scanning"):
                    msg = _banner(
                        f"'{filename}' is still undergoing malware scanning. Preview will unlock once clean.",
                        tone="warn",
                    )
                    return [no_update, no_update, no_update, no_update, no_update, [msg]]
                if status != "clean":
                    msg = _banner(
                        f"🛡️ Preview blocked: '{filename}' did not pass malware scanning ({status}).",
                        tone="error",
                    )
                    return [no_update, no_update, no_update, no_update, no_update, [msg]]

        clean_files = (
            files[files["scan_status"] == "clean"]
            if "scan_status" in files.columns
            else files
        )
        if len(clean_files) > 0:
            file_options, file_value = [], None
            for file in clean_files["filename"]:
                safe_file = os.path.basename(str(file))
                file_path = f"{UPLOAD_DIRECTORY}/{safe_sub_id}/{safe_file}"
                file_options.append({"label": safe_file, "value": file_path})
                if filename == file:
                    file_value = file_path
            return [
                HIDDEN_BLOCK,
                file_options,
                file_value or file_options[0]["value"],
                VISIBLE_BLOCK,
                [],
                no_update,
            ]
        return [no_update] * 6

    def _extract_user_files(items):
        user_files = []
        for item in items or []:
            raw_name = (
                item.get("filename") or item.get("remote_filename") or item.get("local_path")
                if isinstance(item, Mapping)
                else item
            )
            base_name = str(raw_name or "").strip().rsplit("/", 1)[-1]
            lower_name = base_name.lower()
            if (
                not base_name
                or lower_name in _SIDECAR_NAMES
                or lower_name.endswith(_SIDECAR_SUFFIXES)
            ):
                continue
            if base_name not in user_files:
                user_files.append(base_name)
        return user_files

    def _resolve_error_policy(archive_cfg):
        if not archive_cfg:
            return "block"
        raw = archive_cfg.get("validation_error_policy")
        if raw is not None:
            policy = str(raw).strip().lower()
            if policy in ("allow", "confirm", "block"):
                return policy
            return "block"
        # Backward compatibility if an older config still sets allow_validation_errors
        return "allow" if bool(archive_cfg.get("allow_validation_errors", False)) else "block"

    def _confirm_errors_banner(message_text):
        btn_base = {
            "height": "24px",
            "minHeight": "0",
            "margin": "0",
            "padding": "0 10px",
            "boxSizing": "border-box",
            "display": "inline-flex",
            "alignItems": "center",
            "justifyContent": "center",
            "borderRadius": "4px",
            "fontSize": "11.5px",
            "lineHeight": "1",
            "cursor": "pointer",
            "whiteSpace": "nowrap",
        }
        return html.Div(
            style={
                "display": "inline-flex",
                "alignItems": "center",
                "justifyContent": "space-between",
                "gap": "12px",
                "height": "36px",
                "maxWidth": "820px",
                "boxSizing": "border-box",
                "padding": "0 7px 0 12px",
                "marginBottom": "0",
                "borderRadius": "6px",
                "backgroundColor": "rgba(247, 180, 79, 0.10)",
                "border": "1px solid rgba(247, 180, 79, 0.42)",
                "color": "#f7b44f",
                "fontSize": "12px",
                "fontWeight": "500",
            },
            children=[
                html.Span(
                    f"⚠️ {message_text}",
                    title=message_text,
                    style={
                        "overflow": "hidden",
                        "textOverflow": "ellipsis",
                        "whiteSpace": "nowrap",
                    },
                ),
                html.Div(
                    style={"display": "inline-flex", "alignItems": "center", "gap": "6px", "flexShrink": 0},
                    children=[
                        html.Button(
                            "Submit Anyway",
                            id={"type": "submit-errors-confirm-btn", "index": 0},
                            n_clicks=0,
                            style={
                                **btn_base,
                                "backgroundColor": "rgba(247, 180, 79, 0.20)",
                                "border": "1px solid rgba(247, 180, 79, 0.75)",
                                "color": "#ffd180",
                                "fontWeight": "600",
                            },
                        ),
                        html.Button(
                            "Cancel",
                            id={"type": "submit-errors-cancel-btn", "index": 0},
                            n_clicks=0,
                            style={
                                **btn_base,
                                "backgroundColor": "rgba(255, 255, 255, 0.04)",
                                "border": "1px solid #525252",
                                "color": "#d4d4d4",
                                "fontWeight": "500",
                            },
                        ),
                    ],
                ),
            ],
        )

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("grid-notifications", "children", allow_duplicate=True),
            Output("pending-delivery-store", "data", allow_duplicate=True),
            Output("delivery-poll-interval", "disabled", allow_duplicate=True),
            Output("delivery-poll-interval", "n_intervals", allow_duplicate=True),
            Output("pending-submit-payload", "data", allow_duplicate=True),
        ],
        [
         Input("archive-click-store", "data"),
         Input({"type": "submit-errors-confirm-btn", "index": ALL}, "n_clicks"),
        ],
        [
            State("pending-submit-payload", "data"),
            State("dashboard-user", "data"),
            State("submissions", "rowData"),
        ],
        prevent_initial_call=True,
    )
    def handle_archive_click(in_clicked_row, confirm_clicks, pending_payload, state_user, state_row_data):

        triggered = ctx.triggered_id
        is_confirmed = (
            isinstance(triggered, dict)
            and triggered.get("type") == "submit-errors-confirm-btn"
        )
        is_archive_click = triggered == "archive-click-store"

        if is_confirmed:
            if not any(confirm_clicks or []) or not pending_payload or not pending_payload.get("db_id"):
                return [no_update, no_update, no_update, True, no_update, no_update]
            submission_id = pending_payload["db_id"]
            archive_key = str(pending_payload.get("destination") or "ncei").strip().lower()
        elif is_archive_click:
            if not in_clicked_row or not in_clicked_row.get("db_id"):
                return [no_update, no_update, no_update, True, no_update, no_update]
            submission_id = in_clicked_row.get("db_id")
            archive_key = str(in_clicked_row.get("destination") or "ncei").strip().lower()
        else:
            # Ignore mount/unmount events from the ALL pattern-matching button
            return [no_update, no_update, no_update, no_update, no_update, no_update]

        session = Session(postgres_engine)
        try:
            archive_cfg = get_config().get_archive_config(archive_key)
            archive_label = archive_cfg.get("label") or archive_key.upper()
            if archive_cfg and not archive_cfg.get("enabled", True):
                return [
                    no_update,
                    [_banner(f"⚠️ Submissions to {archive_label} are not enabled yet.", tone="warn")],
                    no_update,
                    True,
                    no_update,
                    None,
                ]

            user = get_or_create_current_user(session)
            user_id = user.id
            du = user.email.replace("@", "_at_")
            submission = require_submission_access(session, submission_id, user, require_editable=False)

            data_df = get_data_files(submission_id, "data")
            supp_df = get_data_files(submission_id, "supplemental")
            if len(data_df) == 0:
                return [no_update, [_banner("⚠️ Data file required", tone="warn")], no_update, True, no_update, None]

            for check_df in (data_df, supp_df):
                if not check_df.empty and "scan_status" in check_df.columns:
                    unverified = check_df[check_df["scan_status"] != "clean"]
                    if not unverified.empty:
                        bad_names = ", ".join(unverified["filename"].astype(str).tolist())
                        return [
                            no_update,
                            [
                                _banner(
                                    f"🛡️ All files must pass malware scanning before submission (blocked: {bad_names}).",
                                    tone="warn",
                                )
                            ],
                            no_update,
                            True,
                            no_update,
                            None,
                        ]

            # Enforce per-archive validation-error policy ("block" | "confirm" | "allow")
            error_policy = _resolve_error_policy(archive_cfg)
            error_count = int(submission.error_count or 0)
            plural = "" if error_count == 1 else "s"

            if error_count > 0 and error_policy == "block":
                return [
                    no_update,
                    [
                        _banner(
                            f"⚠️ Fix {error_count} validation error{plural} before submitting to {archive_label}.",
                            tone="warn",
                        )
                    ],
                    no_update,
                    True,
                    no_update,
                    None,
                ]

            if error_count > 0 and error_policy == "confirm" and not is_confirmed:
                msg = (
                    f"This submission has {error_count} validation error{plural}. "
                    f"Submit to {archive_label} anyway?"
                )
                return [
                    no_update,
                    [_confirm_errors_banner(msg)],
                    no_update,
                    True,
                    no_update,
                    {"db_id": str(submission.id), "destination": archive_key},
                ]

            file_mappings = portal.prepare_archive_delivery(
                session, submission, archive_key, archive_cfg
            )
            if file_mappings is not None:
                # Deferred to avoid circular import with portal_core.app_factory
                from portal_core.app_factory import celery_app
                from portal_core.tasks import register_portal_core_tasks

                session.commit()
                register_portal_core_tasks(celery_app)
                celery_app.send_task(
                    "portal_core.deliver_submission_files",
                    kwargs={
                        "submission_id": str(submission.id),
                        "archive_key": archive_key,
                        "file_mappings": file_mappings,
                    },
                )
                backend, _ = resolve_transport_settings(archive_key, archive_cfg)
                mode_note = "local archive staging" if backend == "local" else backend.upper()
                df = get_submissions_with_file_lists(user_id, metadata_url).sort_values(
                    by="date_created", ascending=False
                )
                user_files = _extract_user_files(file_mappings)
                if len(user_files) == 1:
                    msg = f"Queued delivery of {user_files[0]} to {archive_label} ({mode_note})."
                elif user_files:
                    msg = f"Queued delivery of {', '.join(user_files)} to {archive_label} ({mode_note})."
                else:
                    msg = f"Queued delivery of submission to {archive_label} ({mode_note})."

                ok = _banner(msg, tone="queued", spinner=True)
                pending = {
                    "submission_id": str(submission.id),
                    "archive_key": archive_key,
                    "label": archive_label,
                    "expected_count": len(file_mappings),
                }
                return [df.to_dict("records"), [ok], pending, False, 0, None]

            submission.date_submitted_to_ncei = datetime.now()
            submission.submitted_to_ncei = True
            session.add(submission)

            if submission.oads_metadata is None:
                session.rollback()
                return [no_update, [_banner("⚠️ Metadata record required", tone="warn")], no_update, True, no_update, None]

            submission_schema = TypeAdapter(SubmissionSchema).validate_python(submission)
            submission_dir = os.path.join(UPLOAD_DIRECTORY, str(submission.id))
            with open(os.path.join(submission_dir, "submission.json"), "w") as f:
                f.write(json.dumps(submission_schema, default=pydantic_encoder, indent=4))

            contact = f"{submission.oads_metadata.data_submitter[0].first_name} {submission.oads_metadata.data_submitter[0].last_name}"
            ds = submission.oads_metadata.data_submitter[0].contact_information.email.replace("@", "_at_")

            bag_dir = os.path.join(BAG_DIRECTORY, f"bag_{submission.id}")
            tar_dir = os.path.join(TAR_DIRECTORY, f"bag_{submission.id}")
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

            with open(bag_tar + ".sha", "w") as s:
                s.write(sha256sum_func(bag_tar + ".tar"))

            lsftp.send_bag(bag_tar + ".sha", du, ds, submission.id)
            lsftp.send_bag(bag_tar + ".tar", du, ds, submission.id)

            session.commit()
            df = get_submissions_with_file_lists(user_id, metadata_url).sort_values(by="date_created", ascending=False)
            return [df.to_dict("records"), [_banner("✅ Submission Successful", tone="ok")], no_update, True, no_update, None]
        except ValueError as ve:
            session.rollback()
            return [no_update, [_banner(f"⚠️ {ve}", tone="warn")], no_update, True, no_update, None]
        except Exception as e:
            session.rollback()
            return [no_update, [ddk.Notification(title="Error", children=[html.P(str(e))], type="danger")], no_update, True, no_update, None]
        finally:
            session.close()

    @app.callback(
        [
            Output("grid-notifications", "children", allow_duplicate=True),
            Output("pending-submit-payload", "data", allow_duplicate=True),
            Output("archive-click-store", "data", allow_duplicate=True),
        ],
        [Input({"type": "submit-errors-cancel-btn", "index": ALL}, "n_clicks")],
        prevent_initial_call=True,
    )
    def cancel_submit_errors(n_clicks_list):
        if not any(n_clicks_list or []):
            return no_update, no_update, no_update
        return [], None, None
        
    app.clientside_callback(
        """
        function(n_clicks_list) {
            if (!n_clicks_list || !n_clicks_list.some(function(n) { return (n || 0) > 0; })) {
                return window.dash_clientside.no_update;
            }
            return [];
        }
        """,
        Output("grid-notifications", "children", allow_duplicate=True),
        Input({"type": "grid-notifications-close", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )

    @app.callback(
        [
            Output("submissions", "rowData", allow_duplicate=True),
            Output("grid-notifications", "children", allow_duplicate=True),
            Output("pending-delivery-store", "data", allow_duplicate=True),
            Output("delivery-poll-interval", "disabled", allow_duplicate=True),
        ],
        Input("delivery-poll-interval", "n_intervals"),
        [
            State("pending-delivery-store", "data"),
            State("dashboard-user", "data"),
        ],
        prevent_initial_call=True,
    )
    def poll_delivery_status(n_intervals, pending, user_json):
        if not pending:
            return no_update, no_update, None, True

        sub_id = str(pending["submission_id"])
        archive_key = str(pending["archive_key"])
        label = pending.get("label") or archive_key.upper()
        expected_count = int(pending.get("expected_count") or 0)

        with postgres_engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT filename, status, error_detail
                    FROM delivery_attempt
                    WHERE submission_id = :sid
                      AND archive_key = :akey
                    ORDER BY id DESC
                    LIMIT :lim
                    """
                ),
                {
                    "sid": sub_id,
                    "akey": archive_key,
                    "lim": max(expected_count, 1),
                },
            ).mappings().all()

        if len(rows) < max(expected_count, 1):
            return no_update, no_update, no_update, no_update

        statuses = [str(r["status"] or "").lower() for r in rows]
        if any(s not in ("delivered", "failed") for s in statuses):
            return no_update, no_update, no_update, no_update

        failed = [r for r in rows if str(r["status"] or "").lower() == "failed"]
        if failed:
            msg = (
                f"⚠️ Delivery to {label} failed for {len(failed)}/{len(rows)} file(s). "
                f"Please try again later or contact support (ref: {sub_id})."
            )
            return no_update, [_banner(msg, tone="error")], None, True

        user_id = json.loads(user_json)["id"] if user_json else None
        new_rows = no_update
        if user_id and user_id != -1:
            df = get_submissions_with_file_lists(user_id, metadata_url).sort_values(
                by="date_created", ascending=False
            )
            new_rows = df.to_dict("records")

        user_files = _extract_user_files(rows)
        if len(user_files) == 1:
            msg = f"✅ Delivered {user_files[0]} to {label}."
        elif user_files:
            msg = f"✅ Delivered {', '.join(user_files)} to {label}."
        else:
            msg = f"✅ Submission was delivered to {label}."

        return new_rows, [_banner(msg, tone="ok")], None, True