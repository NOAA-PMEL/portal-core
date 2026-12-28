"""Reusable vocabulary fetcher, built-in slimmers, and mtime-aware path resolution."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional
import xml.etree.ElementTree as ET

import requests
import datetime as dt

from portal_core.constants import VOCABULARIES_DIR
from portal_core.utils.logger import app_logger as log


def resolve_vocabulary_path(
    filename: str,
    fallback_dir: Optional[str | Path] = None,
    vocab_dir: Optional[str | Path] = None,
) -> Path:
    """
    Prefer the fresh copy on the persistent mount (VOCABULARIES_DIR), falling
    back to a bundled seed file in `fallback_dir` (e.g. `<portal>/assets/`) if
    the scheduled fetch has not written it yet.
    """
    target_dir = Path(vocab_dir or VOCABULARIES_DIR)
    mounted = target_dir / filename
    if mounted.is_file():
        return mounted
    if fallback_dir is not None:
        seeded = Path(fallback_dir) / filename
        if seeded.is_file():
            return seeded
    return mounted


def get_file_mtime_ns(path: str | Path) -> Optional[int]:
    """Return st_mtime_ns for cache invalidation, or None if missing."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def download_vocabulary(
    url: str,
    filename: str,
    timeout: int = 30,
    target_dir: Optional[str | Path] = None,
) -> bool:
    """Download `url` to `target_dir/filename` atomically via os.replace."""
    dest_dir = Path(target_dir or VOCABULARIES_DIR)
    filepath = dest_dir / filename
    tmp_filepath = dest_dir / f"{filename}.tmp"

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()

        with open(tmp_filepath, "wb") as f:
            f.write(response.content)

        os.replace(tmp_filepath, filepath)
        log.info("Vocabulary updated: %s (%s bytes)", filepath, len(response.content))
        return True
    except Exception as exc:
        if tmp_filepath.exists():
            try:
                tmp_filepath.unlink()
            except OSError:
                pass
        log.error("Failed to download vocabulary %s from %s: %s", filename, url, exc)
        return False


def slim_cf_standard_names(
    xml_filename: str = "cf-standard-name-table.xml",
    json_filename: str = "cf_standard_names.json",
    remove_xml: bool = True,
    target_dir: Optional[str | Path] = None,
) -> bool:
    """Extract {standard_name: canonical_units} (including aliases) into compact JSON."""
    dest_dir = Path(target_dir or VOCABULARIES_DIR)
    xml_path = dest_dir / xml_filename
    if not xml_path.is_file():
        return False

    json_path = dest_dir / json_filename
    tmp_path = dest_dir / f"{json_filename}.tmp"

    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()

        cf_dict: dict[str, str] = {}
        for entry in root.findall("entry"):
            name = (entry.get("id") or "").strip()
            units = (entry.findtext("canonical_units") or "").strip()
            if name and units:
                cf_dict[name] = units

        for alias in root.findall("alias"):
            alias_name = (alias.get("id") or "").strip()
            target_name = (alias.findtext("entry_id") or "").strip()
            if alias_name and target_name and target_name in cf_dict:
                cf_dict[alias_name] = cf_dict[target_name]

        if not cf_dict:
            raise ValueError(f"Extracted 0 CF standard names from {xml_filename}.")

        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(cf_dict.items())), f, indent=2, ensure_ascii=False)

        os.replace(tmp_path, json_path)
        if remove_xml:
            xml_path.unlink(missing_ok=True)
        log.info("Extracted %s CF standard names into %s", len(cf_dict), json_path)
        return True
    except Exception as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        log.error("Failed to slim CF standard names from %s: %s", xml_filename, exc)
        return False


def slim_seavox_collection(
    collection_id: str,
    filename: str,
    target_dir: Optional[str | Path] = None,
) -> bool:
    """Extract active {CODE: prefLabel} pairs from a SeaVoX JSON-LD file."""
    dest_dir = Path(target_dir or VOCABULARIES_DIR)
    filepath = dest_dir / filename
    if not filepath.is_file():
        return False

    collection_id = collection_id.upper()
    uri_marker = f"/collection/{collection_id}/current/"
    tmp_filepath = dest_dir / f"{filename}.tmp"

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            raw_data = json.load(f)

        if "@graph" not in raw_data:
            return True

        entries: dict[str, str] = {}
        for concept in raw_data.get("@graph", []):
            concept_type = concept.get("@type", "")
            if "skos:Collection" in concept_type:
                continue
            if concept.get("owl:deprecated") in (True, "true", "True"):
                continue

            code = None
            for field in ("skos:notation", "dc:identifier"):
                val = concept.get(field)
                if isinstance(val, dict):
                    val = val.get("@value")
                if isinstance(val, str) and val.strip():
                    code = val.strip().split("::")[-1].upper()
                    break

            if not code and isinstance(concept.get("@id"), str):
                uri = concept["@id"].rstrip("/")
                if uri_marker in uri:
                    code = uri.rsplit("/", 1)[-1].upper()

            if not code:
                continue

            raw_label = concept.get("skos:prefLabel")
            if isinstance(raw_label, list):
                raw_label = next(
                    (
                        item
                        for item in raw_label
                        if isinstance(item, dict) and item.get("@language") in (None, "en")
                    ),
                    raw_label[0] if raw_label else "",
                )
            if isinstance(raw_label, dict):
                label = (
                    raw_label.get("@value")
                    if raw_label.get("@language") in (None, "en")
                    else ""
                )
            else:
                label = raw_label

            entries[code] = label.strip() if isinstance(label, str) else ""

        if not entries:
            raise ValueError(f"Extracted 0 active {collection_id} IDs from {filename}.")

        with open(tmp_filepath, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(entries.items())), f, indent=2, ensure_ascii=False)

        os.replace(tmp_filepath, filepath)
        log.info("Extracted %s active %s IDs into %s", len(entries), collection_id, filepath)
        return True
    except Exception as exc:
        if tmp_filepath.exists():
            try:
                tmp_filepath.unlink()
            except OSError:
                pass
        log.error("Failed to slim SeaVoX %s in %s: %s", collection_id, filename, exc)
        return False


def refresh_vocabularies(
    specs: list[dict[str, Any]],
    target_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Fetch and optionally post-process every vocabulary spec in `specs`."""
    dest_dir = Path(target_dir or VOCABULARIES_DIR)
    updated: list[str] = []
    failed: list[str] = []

    for spec in specs:
        url = str(spec["url"])
        filename = str(spec["filename"])
        timeout = int(spec.get("timeout", 30))
        post_process = str(spec.get("post_process") or "").strip().lower()

        ok = download_vocabulary(url, filename, timeout=timeout, target_dir=dest_dir)
        if not ok:
            failed.append(filename)
            continue

        if post_process == "cf_standard_names":
            out_name = str(spec.get("output_filename") or "cf_standard_names.json")
            if slim_cf_standard_names(
                xml_filename=filename,
                json_filename=out_name,
                remove_xml=bool(spec.get("remove_source", True)),
                target_dir=dest_dir,
            ):
                updated.append(out_name)
            else:
                failed.append(out_name)
        elif post_process == "seavox_collection":
            collection_id = str(spec.get("collection_id") or "").strip()
            if collection_id and slim_seavox_collection(
                collection_id=collection_id,
                filename=filename,
                target_dir=dest_dir,
            ):
                updated.append(filename)
            else:
                failed.append(filename)
        else:
            updated.append(filename)

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    status_path = dest_dir / "_status.json"
    tmp_status = dest_dir / "_status.json.tmp"

    try:
        prev = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
    except Exception:
        prev = {}

    files_status = dict(prev.get("files") or {})
    for name in updated:
        files_status[name] = {"status": "ok", "last_updated_at": now_iso}
    for name in failed:
        existing = dict(files_status.get(name) or {})
        existing.update({"status": "failed", "last_attempt_at": now_iso})
        files_status[name] = existing

    status = {
        "target_dir": str(dest_dir),
        "last_run_at": now_iso,
        "last_success_at": now_iso if not failed else prev.get("last_success_at"),
        "updated": updated,
        "failed": failed,
        "files": files_status,
    }

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        with open(tmp_status, "w", encoding="utf-8") as f:
            json.dump(status, f, indent=2, sort_keys=True)
        os.replace(tmp_status, status_path)
    except Exception as exc:
        log.error("Failed to write vocabulary status manifest %s: %s", status_path, exc)

    if failed:
        log.warning(
            "Vocabulary refresh completed with failures: updated=%s failed=%s",
            len(updated),
            failed,
        )
    else:
        log.info("Vocabulary refresh succeeded: updated=%s failed=0", len(updated))

    return status