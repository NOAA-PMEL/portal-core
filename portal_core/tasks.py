"""Celery background tasks owned by portal_core."""
from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from sqlalchemy.orm import Session

from portal_core.config_loader import get_config
from portal_core.constants import (
    INCOMING_RAW_DIRECTORY,
    QUARANTINE_DIRECTORY,
    UPLOAD_DIRECTORY,
    postgres_engine,
)
from portal_core.models.metadata import File, FileScanStatus
from portal_core.security.malware_scanner import (
    ScanVerdict,
    get_malware_scanner,
    promote_or_quarantine_file,
)
from portal_core.utils.logger import app_logger as log


def register_portal_core_tasks(celery_app):
    """Bind portal_core Celery tasks onto `celery_app` idempotently."""
    task_name = "portal_core.scan_uploaded_file"
    if task_name in celery_app.tasks:
        return celery_app.tasks[task_name]

    @celery_app.task(
        name=task_name,
        bind=True,
        max_retries=1,
        default_retry_delay=3,
    )
    def scan_uploaded_file_task(self, file_id: int) -> dict[str, Any]:
        with Session(postgres_engine) as session:
            file_row: Optional[File] = session.get(File, int(file_id))
            if file_row is None:
                log.warning("[scan_uploaded_file_task] File id=%s no longer exists.", file_id)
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
            log.exception("[scan_uploaded_file_task] Unhandled scan failure for file_id=%s", file_id)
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

    return scan_uploaded_file_task