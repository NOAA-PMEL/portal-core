from __future__ import annotations

from pathlib import Path
import time
import flask

from dash import Input, Output, State, dcc, no_update
from dash.exceptions import PreventUpdate
from sqlalchemy import select
from sqlalchemy.orm import Session

from portal_core.constants import UPLOAD_DIRECTORY, postgres_engine
from portal_core.models import File, Submission
from portal_core.models.metadata import FileCategory
from portal_core.utils import get_submissions_with_file_lists
from portal_core.utils.auth_utils import (
    AuthenticationError,
    SubmissionAccessError,
    get_or_create_current_user,
    require_submission_access,
)

_EXPORT_POLL_TIMEOUT_SECONDS = 45.0


def _latest_generated_file_state(
    session: Session, submission_id: str | int
) -> tuple[int, str | None]:
    row = session.execute(
        select(File.id, File.modified)
        .where(
            File.submission_id == str(submission_id),
            File.category == FileCategory.GENERATED.value,
        )
        .order_by(File.id.desc())
        .limit(1)
    ).first()
    if row is None:
        return 0, None
    file_id, modified = row
    return int(file_id or 0), modified.isoformat() if modified is not None else None


def _resolve_latest_generated_nc(
    session: Session, submission_id: str | int
) -> Path | None:
    sub_dir = (Path(UPLOAD_DIRECTORY) / str(submission_id)).resolve()
    gen_dir = (sub_dir / "generated").resolve()
    if not gen_dir.is_relative_to(sub_dir):
        return None

    gen_rows = (
        session.execute(
            select(File)
            .where(
                File.submission_id == str(submission_id),
                File.category == FileCategory.GENERATED.value,
            )
            .order_by(File.id.desc())
        )
        .scalars()
        .all()
    )

    for row in gen_rows:
        for candidate in (
            (sub_dir / row.filename).resolve(),
            (gen_dir / Path(row.filename).name).resolve(),
        ):
            if (
                candidate.suffix == ".nc"
                and candidate.is_relative_to(gen_dir)
                and candidate.is_file()
            ):
                return candidate

    return None


def register_export_download_callbacks(app) -> None:
    @app.callback(
        Output("portal-pending-export-store", "data"),
        Output("portal-export-poll-interval", "disabled"),
        Output("portal-export-poll-interval", "n_intervals"),
        Input("btn-save-metadata", "n_clicks"),
        Input("btn-save-close-metadata", "n_clicks"),
        Input("newly-uploaded-data-file", "data"),
        State("current-submission", "data"),
        prevent_initial_call=True,
    )
    def start_export_polling(save_clicks, save_close_clicks, newly_uploaded, submission_id):
        if not submission_id:
            raise PreventUpdate

        with Session(postgres_engine) as session:
            baseline_id, baseline_mod = _latest_generated_file_state(session, submission_id)

        return (
            {
                "submission_id": str(submission_id),
                "baseline_file_id": baseline_id,
                "baseline_modified": baseline_mod,
                "started_at": time.monotonic(),
            },
            False,
            0,
        )

    @app.callback(
        Output("submissions", "rowData", allow_duplicate=True),
        Output("portal-export-poll-interval", "disabled", allow_duplicate=True),
        Output("portal-pending-export-store", "data", allow_duplicate=True),
        Input("portal-export-poll-interval", "n_intervals"),
        State("portal-pending-export-store", "data"),
        prevent_initial_call=True,
    )
    def poll_generated_export(n_intervals, pending):
        if not pending or not pending.get("submission_id"):
            return no_update, True, None

        submission_id = str(pending["submission_id"])
        baseline_id = int(pending.get("baseline_file_id") or 0)
        baseline_mod = pending.get("baseline_modified")
        elapsed = time.monotonic() - float(pending.get("started_at") or 0)

        if elapsed > _EXPORT_POLL_TIMEOUT_SECONDS:
            return no_update, True, None

        with Session(postgres_engine) as session:
            latest_id, latest_mod = _latest_generated_file_state(session, submission_id)
            is_new_row = latest_id > baseline_id
            is_updated_row = (
                latest_id > 0
                and latest_id == baseline_id
                and latest_mod is not None
                and latest_mod != baseline_mod
            )
            if not (is_new_row or is_updated_row):
                raise PreventUpdate

            if not is_new_row:
                return no_update, True, None

            sub = session.get(Submission, submission_id)
            if sub is None:
                return no_update, True, None
            dashboard_user_id = sub.dashboard_user_id

        df = get_submissions_with_file_lists(dashboard_user_id, "")
        if not df.empty:
            df = df.sort_values(by="date_created", ascending=False)

        return df.to_dict("records"), True, None

    @app.callback(
        Output("portal-nc-download", "data"),
        Input("portal-download-nc-store", "data"),
        prevent_initial_call=True,
    )
    def download_edited_netcdf(payload):
        if not payload or not payload.get("db_id"):
            raise PreventUpdate

        submission_id = payload["db_id"]

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                require_submission_access(
                    session, submission_id, user, require_editable=False
                )
                nc_path = _resolve_latest_generated_nc(session, submission_id)
        except (AuthenticationError, SubmissionAccessError):
            raise PreventUpdate

        if nc_path is None:
            raise PreventUpdate

        return dcc.send_file(str(nc_path), filename=nc_path.name)

    routes_prefix = app.config.routes_pathname_prefix or "/"
    if not routes_prefix.endswith("/"):
        routes_prefix += "/"

    if "portal_download_edited_netcdf" not in app.server.view_functions:
        @app.server.route(
            f"{routes_prefix}edited-netcdf/<submission_id>",
            endpoint="portal_download_edited_netcdf",
        )
        def serve_edited_netcdf(submission_id: str):
            try:
                with Session(postgres_engine) as session:
                    user = get_or_create_current_user(session)
                    require_submission_access(
                        session, submission_id, user, require_editable=False
                    )
                    nc_path = _resolve_latest_generated_nc(session, submission_id)
            except (AuthenticationError, SubmissionAccessError):
                flask.abort(403)

            if nc_path is None:
                flask.abort(404)

            resp = flask.send_file(
                nc_path,
                as_attachment=True,
                download_name=nc_path.name,
                max_age=0,
            )
            resp.headers["Cache-Control"] = "no-store"
            return resp