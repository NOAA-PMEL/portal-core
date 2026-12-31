from sqlalchemy import text, select
from sqlalchemy.orm import Session
from typing import Optional, Union
import pandas as pd

from portal_core.constants import (
    submissions_table,
    postgres_engine,
    files_table
)
from portal_core.models import DashboardUser, File, OadsMetadata, Submission
from portal_core.models.metadata import FileScanStatus
from portal_core.utils.auth_utils import require_submission_access

UserRef = Union[DashboardUser, dict, int]


def _resolve_user(session: Session, user_or_id: UserRef) -> DashboardUser:
    if isinstance(user_or_id, DashboardUser):
        return session.get(DashboardUser, user_or_id.id) or user_or_id
    uid = user_or_id["id"] if isinstance(user_or_id, dict) else int(user_or_id)
    user = session.get(DashboardUser, int(uid))
    if user is None:
        raise LookupError(f"DashboardUser {uid} not found.")
    return user


def delete_file(
    file_id: int, user_or_id: Optional[UserRef] = None
) -> None:
    with Session(postgres_engine) as session:
        file_to_delete = session.query(File).where(File.id == file_id).one()
        if user_or_id is not None:
            user = _resolve_user(session, user_or_id)
            require_submission_access(
                session,
                file_to_delete.submission_id,
                user,
                require_editable=False,
            )

        # Delete any derived/generated File rows referencing this file first
        session.query(File).filter(File.source_file_id == file_id).delete(
            synchronize_session=False
        )
        session.delete(file_to_delete)
        session.commit()


def delete_submission(submission: str, dashboard_user: UserRef) -> None:
    with Session(postgres_engine) as session:
        user = _resolve_user(session, dashboard_user)
        sub_obj = require_submission_access(
            session,
            str(submission),
            user,
            require_editable=False,
        )
        session.delete(sub_obj)
        session.commit()

def get_data_files(submission: str, category: str) -> pd.DataFrame:
    data_files = text(
        f"""
        SELECT
            f.id AS id,
            f.filename AS filename,
            f.created AS modified,
            f.category AS category,
            f.scan_status AS scan_status,
            f.scan_engine AS scan_engine,
            f.scan_detail AS scan_detail,
            f.scanned_at AS scanned_at,
            f.size_bytes AS size_bytes,
            s.id AS submission_id,
            s.dashboard_user_id AS dashboard_user_id,
            s.date_submitted_to_ncei
        FROM {files_table} f
        JOIN {submissions_table} s ON s.id = f.submission_id
        WHERE f.submission_id = :submission_id
          AND f.category = :category
        ORDER BY f.id ASC
        """
    )
    with postgres_engine.begin() as conn:
        df = pd.read_sql_query(
            data_files,
            conn,
            params={"submission_id": str(submission), "category": str(category)},
        )
    df["delete"] = "Delete"
    return df


def file_exists(submission_id: str, filename: str, category: str) -> bool:
    with Session(postgres_engine) as session:
        stmt = (
            select(File)
            .where(File.submission_id == submission_id)
            .where(File.filename == filename)
            .where(File.category == category)
        )
        files = session.scalars(stmt).all()
        return len(files) >= 1


def lookup_use_by_email(dashboard_user_email: str) -> Optional[DashboardUser]:
    with Session(postgres_engine) as session:
        stmt = select(DashboardUser).where(
            DashboardUser.email == dashboard_user_email
        )
        persons = session.scalars(stmt).all()
        if len(persons) == 1:
            user = persons[0]
            session.expunge(user)
            return user
        if len(persons) > 1:
            # Shouldn't happend as there is a unique constraint on the mail field of submitter
            print(
                str(len(persons)),
                "**Error: USERS FOUND WITH THE SAME EMAIL",
                dashboard_user_email,
                "!!!",
            )
        return None


def get_submissions_with_file_lists(dashboard_user_id, metadata_url):
    data_select = text(
        f"""
        SELECT
            a.id,
            a.created,
            a.submitted_to_ncei,
            a.date_submitted_to_ncei,
            a.error_count,
            a.warning_count,
            b.filename AS filename,
            b.category AS category
        FROM {submissions_table} a
        LEFT JOIN {files_table} b
            ON a.id = b.submission_id
           AND b.scan_status = 'clean'
        WHERE a.dashboard_user_id = :user_id
        """
    )
    with postgres_engine.begin() as conn:
        df = pd.read_sql_query(
            data_select, conn, params={"user_id": int(dashboard_user_id)}
        )
    if not df.empty:
        counts_df = df[["id", "error_count", "warning_count"]].drop_duplicates(
            subset=["id"]
        )

        df = (
            df.groupby(
                [
                    "id",
                    "created",
                    "submitted_to_ncei",
                    "date_submitted_to_ncei",
                    "category",
                ],
                dropna=False,
            )["filename"]
            .apply(list)
            .reset_index()
        )
        df = df.pivot(
            index=[
                "id",
                "created",
                "submitted_to_ncei",
                "date_submitted_to_ncei",
            ],
            columns="category",
            values="filename",
        ).reset_index()

        df.columns.name = None
        df = df.merge(counts_df, on="id", how="left")
        df["error_count"] = df["error_count"].apply(
            lambda x: int(x) if pd.notna(x) else None
        )
        df["warning_count"] = df["warning_count"].apply(
            lambda x: int(x) if pd.notna(x) else None
        )

        df = df.rename(
            columns={
                "data": "data_files",
                "supplemental": "supp_files",
                "created": "date_created",
            }
        )
        df["edit"] = "Edit"
        df["delete"] = "Delete"
        df["submit"] = "Submit to NCEI"
        df["date_created"] = pd.to_datetime(df["date_created"]).dt.strftime(
            "%Y-%m-%d"
        )

        # Aggregate latest delivered timestamp per destination from delivery_attempt
        delivery_map: dict[str, list[tuple[pd.Timestamp, str]]] = {}
        sub_ids = df["id"].dropna().astype(str).tolist()
        if sub_ids:
            from portal_core.config_loader import get_config

            try:
                cfg = get_config()
            except RuntimeError:
                cfg = None

            delivery_query = text(
                """
                SELECT
                    da.submission_id,
                    da.archive_key,
                    MAX(da.delivered_at) AS last_delivered_at
                FROM delivery_attempt da
                JOIN submission s ON s.id = da.submission_id
                WHERE s.dashboard_user_id = :user_id
                  AND da.status = 'delivered'
                  AND da.delivered_at IS NOT NULL
                GROUP BY da.submission_id, da.archive_key
                ORDER BY last_delivered_at DESC
                """
            )
            with postgres_engine.begin() as conn:
                deliv_df = pd.read_sql_query(
                    delivery_query, conn, params={"user_id": int(dashboard_user_id)}
                )

            for _, drow in deliv_df.iterrows():
                sid = str(drow["submission_id"])
                akey = str(drow["archive_key"]).strip().lower()
                ts = pd.to_datetime(drow["last_delivered_at"])
                acfg = cfg.get_archive_config(akey) if cfg else {}
                label = acfg.get("label") or akey.upper()
                delivery_map.setdefault(sid, []).append(
                    (ts, f"{label}: {ts.strftime('%Y-%m-%d %H:%M')} UTC")
                )

        def _format_submitted(row):
            sid = str(row["id"])
            entries = delivery_map.get(sid, [])
            if entries:
                entries_sorted = sorted(entries, key=lambda x: x[0], reverse=True)
                return "\n".join(line for _, line in entries_sorted)
            legacy_dt = row.get("date_submitted_to_ncei")
            if pd.notna(legacy_dt):
                ts = pd.to_datetime(legacy_dt)
                return f"NCEI: {ts.strftime('%Y-%m-%d %H:%M')} UTC"
            return ""

        def _last_submitted_ts(row):
            sid = str(row["id"])
            entries = delivery_map.get(sid, [])
            if entries:
                return float(max(ts for ts, _ in entries).timestamp())
            legacy_dt = row.get("date_submitted_to_ncei")
            if pd.notna(legacy_dt):
                return float(pd.to_datetime(legacy_dt).timestamp())
            return 0.0

        df["date_submitted"] = df.apply(_format_submitted, axis=1)
        df["last_submitted_ts"] = df.apply(_last_submitted_ts, axis=1)
    else:
        df = pd.DataFrame(
            columns=[
                "id",
                "date_created",
                "submitted_to_ncei",
                "date_submitted_to_ncei",
                "error_count",
                "warning_count",
                "data_files",
                "supp_files",
                "edit",
                "delete",
                "submit",
                "date_submitted",
                "last_submitted_ts"
            ]
        )
    return df


def update_submission_validation_counts(
    submission_id: str,
    error_count: Optional[int],
    warning_count: Optional[int],
    user_or_id: Optional[UserRef] = None,
) -> None:
    """Persist validation error/warning counts for a submission row."""
    with Session(postgres_engine) as session:
        if user_or_id is not None:
            user = _resolve_user(session, user_or_id)
            sub = require_submission_access(
                session, submission_id, user, require_editable=False
            )
        else:
            sub = session.get(Submission, submission_id)
        if sub is not None:
            sub.error_count = error_count
            sub.warning_count = warning_count
            session.commit()


def get_submissions_with_counts(dashboard_user_id, metadata_url):
    data_select = text(
        f"""
        SELECT
            a.id,
            a.submitted_to_ncei,
            a.date_submitted_to_ncei,
            COUNT(b.filename) AS data_count
        FROM {submissions_table} a
        LEFT JOIN {files_table} b
            ON a.id = b.submission_id
        WHERE a.dashboard_user_id = :user_id
        GROUP BY a.id, a.submitted_to_ncei, a.date_submitted_to_ncei
        """
    )
    with postgres_engine.begin() as conn:
        df = pd.read_sql_query(
            data_select, conn, params={"user_id": int(dashboard_user_id)}
        )

    if not df.empty:
        df["edit"] = "Edit"
        df["edit_metadata"] = (
            "[Edit Metadata](" + metadata_url + df["id"].astype(str) + ")"
        )
        df["delete"] = "Delete"
        df["preview"] = "Preview"
        df["submit"] = "Submit to NCEI"
    return df


def insert_file(
    submission_id: str,
    filename: str,
    mime: str,
    category: str,
    user_or_id: Optional[UserRef] = None,
    scan_status: str = FileScanStatus.PENDING_SCAN.value,
    size_bytes: Optional[int] = None,
) -> int:
    with Session(postgres_engine) as session:
        if user_or_id is not None:
            user = _resolve_user(session, user_or_id)
            require_submission_access(
                session, submission_id, user, require_editable=False
            )
        file = File(
            submission_id=submission_id,
            filename=filename,
            mime=mime,
            category=category,
            scan_status=scan_status,
            size_bytes=size_bytes,
        )
        session.add(file)
        session.flush()
        new_file_id = int(file.id)
        session.commit()
        return new_file_id


def insert_submission(submission: str, dashboard_user_id: int) -> None:
    stmt = text(
        f"""
        INSERT INTO {submissions_table} (
            id,
            dashboard_user_id
        )
        VALUES (
            :submission_id,
            :user_id
        ) ON CONFLICT DO NOTHING
        """
    )
    with postgres_engine.begin() as conn:
        conn.execute(
            stmt,
            {
                "submission_id": str(submission),
                "user_id": int(dashboard_user_id),
            },
        )


def get_or_create_oads_metadata_id(session: Session, submission_id: str) -> int:
    """Return OadsMetadata.id for a submission, creating a blank row if needed."""
    oads = (
        session.query(OadsMetadata)
        .filter_by(submission_id=submission_id)
        .first()
    )
    if oads is None:
        oads = OadsMetadata(submission_id=submission_id)
        session.add(oads)
        session.flush()
    return oads.id


def get_oads_metadata_id(session, submission_id: str) -> Optional[int]:
    """Read-only lookup -- does NOT create a row if one doesn't exist yet."""
    stmt = select(OadsMetadata.id).where(
        OadsMetadata.submission_id == submission_id
    )
    return session.execute(stmt).scalar_one_or_none()

def _persist_and_refresh_validation_counts(
    submission_id: str,
    problems: list[dict],
    *,
    validated: bool = True,
) -> list[dict]:
    """Persist error/warning counts for a submission and return refreshed grid rows."""
    from dash import no_update
    from sqlalchemy.orm import Session
    from portal_core.constants import postgres_engine
    from portal_core.models import Submission

    if validated:
        error_count: Optional[int] = sum(1 for p in problems if p.get("severity") == "error")
        warning_count: Optional[int] = sum(1 for p in problems if p.get("severity") == "warning")
    else:
        error_count = None
        warning_count = None
    update_submission_validation_counts(submission_id, error_count, warning_count)

    with Session(postgres_engine) as session:
        sub = session.get(Submission, submission_id)
        if sub is None:
            return no_update
        dashboard_user_id = sub.dashboard_user_id

    df = get_submissions_with_file_lists(dashboard_user_id, "")
    if not df.empty:
        df = df.sort_values(by="date_created", ascending=False)
    return df.to_dict("records")