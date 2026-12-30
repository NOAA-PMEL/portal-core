"""Celery background tasks owned by portal_core."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import threading
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import (
    INCOMING_RAW_DIRECTORY,
    QUARANTINE_DIRECTORY,
    UPLOAD_DIRECTORY,
    postgres_engine,
)
from portal_core.models.metadata import DeliveryAttempt, File, FileScanStatus, Submission
from portal_core.security.malware_scanner import (
    ScanVerdict,
    get_malware_scanner,
    promote_or_quarantine_file,
)
from portal_core.sftp.transport import (
    TransferError,
    get_storage_transport,
    resolve_transport_settings,
)
from portal_core.utils.vocabularies import refresh_vocabularies
from portal_core.utils.logger import app_logger as log

_NETCDF_EXPORT_LOCK = threading.Lock()


def _ensure_in_clean_zone(local_path: Path) -> Path:
    """Assert local_path resolves inside UPLOAD_DIRECTORY."""
    clean_root = Path(UPLOAD_DIRECTORY).resolve()
    resolved = local_path.resolve()
    try:
        resolved.relative_to(clean_root)
    except ValueError as exc:
        raise TransferError(
            f"Refusing to deliver file outside clean zone ({clean_root}): {resolved}"
        ) from exc
    return resolved


def _assert_submission_files_clean(session: Session, submission_id: str) -> None:
    """Fail closed if any file attached to submission_id is not marked clean."""
    rows = session.execute(
        select(File).where(File.submission_id == str(submission_id))
    ).scalars().all()
    if not rows:
        raise TransferError(f"No files found for submission {submission_id}.")

    blocked = [
        f"{r.filename} ({r.scan_status})"
        for r in rows
        if str(r.scan_status or "").strip().lower() != FileScanStatus.CLEAN.value
    ]
    if blocked:
        raise TransferError(
            f"Blocked delivery for submission {submission_id}; unverified file(s): {', '.join(blocked)}"
        )


def run_file_scan(file_id: int) -> dict[str, Any]:
    """Scan a single uploaded file and promote or quarantine it."""
    with Session(postgres_engine) as session:
        file_row: Optional[File] = session.get(File, int(file_id))
        if file_row is None:
            log.warning("[run_file_scan] File id=%s no longer exists.", file_id)
            return {"file_id": file_id, "status": "deleted"}

        if file_row.scan_status == FileScanStatus.CLEAN.value:
            return {"file_id": file_id, "status": file_row.scan_status}

        submission_id = str(file_row.submission_id)
        filename = str(file_row.filename)
        file_row.scan_status = FileScanStatus.SCANNING.value
        session.commit()

    try:
        cfg = get_config()
        backend = cfg.SCANNER_BACKEND
        settings = cfg.SCANNER_SETTINGS
    except RuntimeError:
        backend = None
        settings = None

    try:
        scanner = get_malware_scanner(backend=backend, settings=settings)
        result = promote_or_quarantine_file(
            submission_id=submission_id,
            file_id=int(file_id),
            filename=filename,
            incoming_raw_root=INCOMING_RAW_DIRECTORY,
            clean_upload_root=UPLOAD_DIRECTORY,
            quarantine_root=QUARANTINE_DIRECTORY,
            scanner=scanner,
        )
        final_status = result.verdict.value
        engine_used = result.engine
        detail = (result.detail or "")[:512]
    except Exception as exc:
        log.exception("[run_file_scan] Unhandled scan failure for file_id=%s", file_id)
        final_status = ScanVerdict.ERROR.value
        engine_used = backend or "unknown"
        detail = f"Scanner exception: {exc}"[:512]

    with Session(postgres_engine) as session:
        file_row = session.get(File, int(file_id))
        if file_row is not None:
            file_row.scan_status = final_status
            file_row.scan_engine = engine_used
            file_row.scan_detail = detail
            file_row.scanned_at = dt.datetime.utcnow()
            session.commit()

    return {
        "file_id": int(file_id),
        "submission_id": submission_id,
        "filename": filename,
        "scan_status": final_status,
        "scan_engine": engine_used,
        "scan_detail": detail,
    }

def run_netcdf_export(
    submission_id: str,
    portal_global_attr_fields: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Build a metadata-only patched NetCDF copy + .sha256 sidecar and upsert its File row."""
    # Deferred so tabular PortalEngine apps and Beat workers don't import netCDF4 on startup.
    from portal_core.utils.netcdf_parser import (
        load_netcdf_metadata,
        load_original_netcdf_metadata,
    )
    from portal_core.utils.netcdf_patcher import NetcdfMetadataPatcher
    from portal_core.utils.submission_export import NETCDF_MIME, generate_derived_file

    sub_id = str(submission_id)
    attr_fields = tuple(portal_global_attr_fields or ())
    patcher = NetcdfMetadataPatcher()

    with _NETCDF_EXPORT_LOCK:
        with Session(postgres_engine) as session:
            current = load_netcdf_metadata(
                session,
                sub_id,
                portal_global_attr_fields=attr_fields,
            )
            if not current:
                log.info(
                    "[run_netcdf_export] Skipping submission_id=%s (no parsed NetCDF metadata yet).",
                    sub_id,
                )
                return {"submission_id": sub_id, "status": "skipped", "reason": "no_metadata"}

            original = load_original_netcdf_metadata(session, sub_id)

            def _patch(src: Path, dst: Path) -> None:
                patcher.patch(
                    source_path=src,
                    metadata_dict=current,
                    output_path=dst,
                    original_metadata_dict=original,
                )

            try:
                result = generate_derived_file(
                    session,
                    sub_id,
                    _patch,
                    mime=NETCDF_MIME,
                )
            except FileNotFoundError as exc:
                log.warning("[run_netcdf_export] Skipping submission_id=%s: %s", sub_id, exc)
                return {"submission_id": sub_id, "status": "skipped", "reason": str(exc)}
            except Exception as exc:
                session.rollback()
                log.exception(
                    "[run_netcdf_export] Failed to generate edited NetCDF for submission_id=%s",
                    sub_id,
                )
                return {"submission_id": sub_id, "status": "error", "detail": str(exc)}

            gen_row = session.get(File, result.generated_file_id)
            if gen_row is not None:
                gen_row.modified = dt.datetime.utcnow()

            session.commit()

    log.info(
        "[run_netcdf_export] GENERATED file_id=%s submission_id=%s output=%s sha256=%s",
        result.generated_file_id,
        sub_id,
        result.relative_filename,
        result.sha256,
    )
    return {
        "submission_id": sub_id,
        "status": "generated",
        "generated_file_id": result.generated_file_id,
        "output": result.relative_filename,
        "sha256": result.sha256,
    }


def enqueue_netcdf_export(
    submission_id: str,
    portal_global_attr_fields: tuple[str, ...] | list[str] = (),
) -> None:
    """Dispatch edited NetCDF export via a local Workspace thread or Celery in production."""
    sub_id = str(submission_id)
    attr_fields = list(portal_global_attr_fields or ())
    use_celery = os.environ.get("WORKSPACE_USE_CELERY", "").strip().lower() in ("1", "true", "yes")

    if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE" and not use_celery:
        log.info(
            "[enqueue_netcdf_export] Running local Workspace export for submission_id=%s",
            sub_id,
        )
        threading.Thread(
            target=run_netcdf_export,
            args=(sub_id, attr_fields),
            daemon=True,
            name=f"workspace-export-{sub_id}",
        ).start()
        return

    # Deferred to avoid circular import with portal_core.app_factory (line 20 imports tasks before celery_app).
    from portal_core.app_factory import celery_app

    register_portal_core_tasks(celery_app)
    celery_app.send_task(
        "portal_core.export_edited_netcdf",
        kwargs={
            "submission_id": sub_id,
            "portal_global_attr_fields": attr_fields,
        },
    )

def register_portal_core_tasks(celery_app):
    """Bind portal_core Celery tasks onto `celery_app` idempotently."""
    scan_task_name = "portal_core.scan_uploaded_file"
    if scan_task_name not in celery_app.tasks:

        @celery_app.task(
            name=scan_task_name,
            bind=True,
            max_retries=1,
            default_retry_delay=3,
        )
        def scan_uploaded_file_task(self, file_id: int) -> dict[str, Any]:
            return run_file_scan(file_id)
            
    deliver_task_name = "portal_core.deliver_submission_files"
    if deliver_task_name not in celery_app.tasks:

        @celery_app.task(
            name=deliver_task_name,
            bind=True,
            max_retries=3,
        )
        def deliver_submission_files_task(
            self,
            submission_id: str,
            archive_key: str,
            file_mappings: list[dict[str, str]],
        ) -> dict[str, Any]:
            sub_id = str(submission_id)
            norm_key = str(archive_key).strip().lower()
            attempt_num = int(getattr(self.request, "retries", 0)) + 1

            with Session(postgres_engine) as session:
                _assert_submission_files_clean(session, sub_id)

            try:
                archive_cfg = get_config().get_archive_config(norm_key)
            except RuntimeError:
                archive_cfg = {}

            backend, settings = resolve_transport_settings(norm_key, archive_cfg)
            transport = get_storage_transport(backend=backend, settings=settings)
            delivered: list[dict[str, Any]] = []

            try:
                with transport:
                    for item in file_mappings:
                        safe_local = _ensure_in_clean_zone(Path(item["local_path"]))
                        remote_path = str(item["remote_path"])
                        expected_sha = item.get("expected_sha256")

                        with Session(postgres_engine) as session:
                            attempt = DeliveryAttempt(
                                submission_id=sub_id,
                                archive_key=norm_key,
                                backend=transport.backend_name,
                                filename=safe_local.name,
                                local_path=str(safe_local),
                                remote_path=remote_path,
                                status="uploading",
                                attempt_count=attempt_num,
                            )
                            session.add(attempt)
                            session.commit()
                            attempt_id = attempt.id

                        try:
                            res = transport.upload(
                                safe_local,
                                remote_path,
                                expected_sha256=expected_sha,
                                metadata={
                                    "submission_id": sub_id,
                                    "archive_key": norm_key,
                                },
                            )
                        except Exception as exc:
                            with Session(postgres_engine) as session:
                                rec = session.get(DeliveryAttempt, attempt_id)
                                if rec is not None:
                                    rec.status = "failed"
                                    rec.error_detail = str(exc)[:2048]
                                    session.commit()
                            raise

                        with Session(postgres_engine) as session:
                            rec = session.get(DeliveryAttempt, attempt_id)
                            if rec is not None:
                                rec.status = "delivered"
                                rec.endpoint = res.endpoint
                                rec.sha256 = res.sha256
                                rec.size_bytes = res.size_bytes
                                rec.etag = res.etag
                                rec.delivered_at = dt.datetime.utcnow()
                                session.commit()

                        delivered.append(
                            {
                                "filename": safe_local.name,
                                "remote_path": res.remote_path,
                                "endpoint": res.endpoint,
                                "sha256": res.sha256,
                                "size_bytes": res.size_bytes,
                            }
                        )

                with Session(postgres_engine) as session:
                    sub = session.get(Submission, sub_id)
                    if sub is not None and norm_key == "ncei":
                        sub.submitted_to_ncei = True
                        sub.date_submitted_to_ncei = dt.datetime.utcnow()
                        session.commit()

            except Exception as exc:
                if self.request.retries < self.max_retries:
                    countdown = min(300, 10 * (2 ** self.request.retries))
                    log.warning(
                        "[deliver_submission_files_task] Attempt %s failed for %s -> %s; retrying in %ss: %s",
                        attempt_num,
                        sub_id,
                        norm_key,
                        countdown,
                        exc,
                    )
                    raise self.retry(exc=exc, countdown=countdown)
                log.exception(
                    "[deliver_submission_files_task] Exhausted retries for %s -> %s",
                    sub_id,
                    norm_key,
                )
                raise

            log.info(
                "[deliver_submission_files_task] Delivered %s file(s) for submission %s -> %s (%s)",
                len(delivered),
                sub_id,
                norm_key,
                transport.backend_name,
            )
            return {
                "submission_id": sub_id,
                "archive_key": norm_key,
                "backend": transport.backend_name,
                "delivered": delivered,
            }

    vocab_task_name = "portal_core.refresh_vocabularies"
    if vocab_task_name not in celery_app.tasks:

        @celery_app.task(name=vocab_task_name)
        def refresh_vocabularies_task() -> dict[str, Any]:
            try:
                cfg = get_config()
            except RuntimeError:
                log.warning("[refresh_vocabularies_task] Config not initialized; skipping.")
                return {"updated": [], "failed": [], "skipped": True}

            if not cfg.VOCABULARIES:
                return {"updated": [], "failed": [], "skipped": True}

            return refresh_vocabularies(cfg.VOCABULARIES)

    export_task_name = "portal_core.export_edited_netcdf"
    if export_task_name not in celery_app.tasks:

        @celery_app.task(name=export_task_name)
        def export_edited_netcdf_task(
            submission_id: str,
            portal_global_attr_fields: list[str] | None = None,
        ) -> dict[str, Any]:
            return run_netcdf_export(
                submission_id=submission_id,
                portal_global_attr_fields=portal_global_attr_fields or (),
            )

    # Register periodic refresh schedule on Celery Beat
    try:
        hours = get_config().VOCABULARY_REFRESH_HOURS
    except RuntimeError:
        hours = 168.0  # weekly fallback before init_config runs

    beat_schedule = dict(getattr(celery_app.conf, "beat_schedule", None) or {})
    beat_schedule["portal-core-refresh-vocabularies"] = {
        "task": vocab_task_name,
        "schedule": max(3600.0, hours * 3600.0),
    }
    celery_app.conf.beat_schedule = beat_schedule

    return celery_app.tasks[scan_task_name]