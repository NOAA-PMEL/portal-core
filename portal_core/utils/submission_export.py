from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from portal_core.constants import UPLOAD_DIRECTORY
from portal_core.models import File, Submission
from portal_core.models.metadata import FileCategory

NETCDF_MIME = "application/x-netcdf"


@dataclass
class GeneratedFileResult:
    submission_id: str
    source_file_id: int
    generated_file_id: int
    source_path: Path
    output_path: Path
    relative_filename: str
    sha256_path: Path
    sha256: str


@dataclass
class SubmissionExportBundle:
    generated: GeneratedFileResult
    manifest_path: Path | None = None


def compute_sha256(file_path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256_sidecar(file_path: str | Path) -> tuple[Path, str]:
    target = Path(file_path)
    sha_hex = compute_sha256(target)
    sha_path = target.parent / f"{target.name}.sha256"
    sha_path.write_text(f"{sha_hex}  {target.name}\n", encoding="utf-8")
    return sha_path, sha_hex


def generate_derived_file(
    session: Session,
    submission_id: str,
    patch_fn: Callable[[Path, Path], None],
    *,
    source_file_id: int | None = None,
    output_filename: str | None = None,
    mime: str | None = None,
    subdir: str = "generated",
) -> GeneratedFileResult:
    """
    Generic derived-file generator (ready for portal-core extraction):
    creates a patched copy of a FileCategory.DATA file, writes a .sha256
    sidecar, and upserts a 1-to-1 FileCategory.GENERATED row linked via
    source_file_id.
    """
    submission = session.get(Submission, submission_id)
    if submission is None:
        raise ValueError(f"Submission {submission_id} not found")

    query = select(File).where(
        File.submission_id == submission_id,
        File.category == FileCategory.DATA.value,
        File.scan_status == "clean",
    )
    if source_file_id is not None:
        query = query.where(File.id == source_file_id)
    else:
        query = query.order_by(File.id.asc())

    source_file = session.execute(query).scalars().first()
    if source_file is None:
        raise FileNotFoundError(
            f"No source data file found for submission {submission_id}"
        )

    submission_dir = Path(UPLOAD_DIRECTORY) / str(submission_id)
    source_path = submission_dir / source_file.filename
    if not source_path.is_file():
        raise FileNotFoundError(f"Source file missing on disk: {source_path}")

    canonical_name = Path(output_filename or Path(source_file.filename).name).name
    rel_path = Path(subdir) / canonical_name if subdir else Path(canonical_name)
    output_path = submission_dir / rel_path

    if output_path.resolve() == source_path.resolve():
        raise ValueError(
            f"Refusing to overwrite original uploaded file in place: {source_path}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    patch_fn(source_path, output_path)
    sha_path, sha_hex = write_sha256_sidecar(output_path)

    generated_record = session.execute(
        select(File).where(File.source_file_id == source_file.id)
    ).scalars().first()

    resolved_mime = mime or source_file.mime or "application/octet-stream"
    rel_filename_str = rel_path.as_posix()

    gen_size_bytes = output_path.stat().st_size if output_path.exists() else None
    if generated_record is None:
        generated_record = File(
            submission_id=submission_id,
            filename=rel_filename_str,
            category=FileCategory.GENERATED.value,
            mime=resolved_mime,
            source_file_id=source_file.id,
            scan_status="clean",
            scan_engine="internal_generated",
            scan_detail="Generated from verified clean source NetCDF",
            size_bytes=gen_size_bytes,
        )
        session.add(generated_record)
    else:
        old_path = submission_dir / generated_record.filename
        if old_path != output_path and old_path.exists():
            old_path.unlink(missing_ok=True)
            old_sha = old_path.parent / f"{old_path.name}.sha256"
            old_sha.unlink(missing_ok=True)
        generated_record.filename = rel_filename_str
        generated_record.category = FileCategory.GENERATED.value
        generated_record.mime = resolved_mime
        generated_record.scan_status = "clean"
        generated_record.scan_engine = "internal_generated"
        generated_record.scan_detail = "Generated from verified clean source NetCDF"
        generated_record.size_bytes = gen_size_bytes
        session.add(generated_record)

    session.flush()

    return GeneratedFileResult(
        submission_id=submission_id,
        source_file_id=source_file.id,
        generated_file_id=generated_record.id,
        source_path=source_path,
        output_path=output_path,
        relative_filename=rel_filename_str,
        sha256_path=sha_path,
        sha256=sha_hex,
    )