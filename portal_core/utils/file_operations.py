"""
Helper functions for file operations across three-zone malware scan directories.
"""
import base64
import hashlib
import os
import shutil
from datetime import datetime
from pathlib import Path

from portal_core.constants import (
    ARCHIVE_DIRECTORY,
    INCOMING_RAW_DIRECTORY,
    UPLOAD_DIRECTORY,
)


def sha256sum(filename):
    h = hashlib.sha256()
    b = bytearray(128 * 1024)
    mv = memoryview(b)
    with open(filename, "rb", buffering=0) as f:
        while n := f.readinto(mv):
            h.update(mv[:n])
    return h.hexdigest()


def archive_file(file_name, dashboard_user, sid):
    """
    Archive a clean file from UPLOAD_DIRECTORY on deletion/replacement.
    If the file is still in INCOMING_RAW_DIRECTORY (unverified), delete the raw bytes
    rather than archiving them. Quarantined files stay locked in QUARANTINE_DIRECTORY.
    """
    safe_sid = os.path.basename(str(sid))
    safe_name = os.path.basename(str(file_name))

    clean_path = Path(UPLOAD_DIRECTORY) / safe_sid / safe_name
    if clean_path.is_file():
        dest_dir = Path(ARCHIVE_DIRECTORY) / safe_sid
        dest_dir.mkdir(parents=True, exist_ok=True)
        destination = dest_dir / f"{safe_name}.{datetime.now().isoformat()}"
        shutil.move(str(clean_path), str(destination))

    raw_path = Path(INCOMING_RAW_DIRECTORY) / safe_sid / safe_name
    if raw_path.is_file():
        raw_path.unlink(missing_ok=True)


def save_file(submission_id, contents, filename) -> int:
    """
    Stage raw uploaded bytes into INCOMING_RAW_DIRECTORY (Zone 1).
    Files only enter UPLOAD_DIRECTORY after promote_or_quarantine_file() verifies ScanVerdict.CLEAN.
    Returns the byte size of the uploaded file.
    """
    safe_sid = os.path.basename(str(submission_id))
    safe_name = os.path.basename(str(filename))
    if not safe_sid or not safe_name:
        raise ValueError("Invalid submission_id or filename.")

    encoded = contents.encode("utf8").split(b";base64,", 1)[1]
    raw_bytes = base64.decodebytes(encoded)

    raw_dir = Path(INCOMING_RAW_DIRECTORY) / safe_sid
    raw_dir.mkdir(parents=True, exist_ok=True)
    target_path = raw_dir / safe_name
    with target_path.open("wb") as fp:
        fp.write(raw_bytes)

    return len(raw_bytes)