"""Catalog mapping original (Chinese) score names to output artifacts.

New artifacts keep natural names derived from the source PDF while legacy
ASCII-safe hashed files such as ``score-86475122.mxl`` remain supported;
``output/index.json`` records the original PDF name, editable display title,
engine, timing and QC summary.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths

INDEX_NAME = "index.json"
INDEX_VERSION = 1
ALLOWED_SUFFIXES = (".mxl", ".musicxml")
MAX_TITLE_LEN = 160
_INDEX_LOCK = threading.RLock()


class CatalogError(ValueError):
    """Raised for invalid catalog operations or unsafe artifact paths."""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def index_path(output_dir: Path | str) -> Path:
    return Path(output_dir) / INDEX_NAME


def _empty_index() -> dict[str, Any]:
    return {"version": INDEX_VERSION, "entries": [], "ignored": []}


def normalize_rel_path(name: str) -> str:
    """Validate an artifact path relative to output/ (blocks traversal)."""
    if not isinstance(name, str):
        raise CatalogError("invalid artifact path")
    raw = name.strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw or "\x00" in raw:
        raise CatalogError("invalid artifact path")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts) or len(parts) > 4:
        raise CatalogError("invalid artifact path")
    rel = "/".join(parts)
    if not rel.lower().endswith(ALLOWED_SUFFIXES):
        raise CatalogError("unsupported artifact type")
    return rel


def resolve_artifact(output_dir: Path | str, name: str) -> Path:
    """Resolve an artifact inside output_dir, rejecting traversal/escapes."""
    base = Path(output_dir).resolve()
    rel = normalize_rel_path(name)
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise CatalogError("artifact path escapes output directory")
    if not target.is_file():
        raise FileNotFoundError(f"artifact not found: {rel}")
    return target


def relative_output_file(output_dir: Path | str, artifact: Path | str) -> str | None:
    """Return the artifact path relative to output_dir, or None if outside."""
    base = Path(output_dir).resolve()
    target = Path(artifact).resolve()
    try:
        rel = target.relative_to(base).as_posix()
    except ValueError:
        return None
    try:
        return normalize_rel_path(rel)
    except CatalogError:
        return None


def _read_index(output_dir: Path | str) -> dict[str, Any]:
    path = index_path(output_dir)
    if not path.is_file():
        return _empty_index()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _empty_index()
    if not isinstance(raw, dict):
        return _empty_index()
    entries = raw.get("entries")
    ignored = raw.get("ignored")
    clean_entries: list[dict[str, Any]] = []
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict) and isinstance(item.get("outputFile"), str):
                clean_entries.append(dict(item))
    clean_ignored = (
        [item for item in ignored if isinstance(item, str)]
        if isinstance(ignored, list)
        else []
    )
    return {
        "version": INDEX_VERSION,
        "entries": clean_entries,
        "ignored": clean_ignored,
    }


def _write_index(output_dir: Path | str, data: dict[str, Any]) -> Path:
    path = index_path(output_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f"{path.name}.tmp-{secrets.token_hex(3)}")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def register_conversion(
    output_dir: Path | str,
    artifact: Path | str,
    *,
    original_name: str,
    display_title: str | None = None,
    engine: str,
    engine_version: str | None = None,
    elapsed_seconds: float | None = None,
    summary: dict[str, Any] | None = None,
    postprocess_report: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Upsert the catalog record for one converted artifact."""
    base = Path(output_dir)
    rel = relative_output_file(base, artifact)
    artifact_path = Path(artifact)
    external = rel is None
    if rel is None:
        rel = artifact_path.name
        normalize_rel_path(rel)
    title = (display_title or Path(original_name).stem or artifact_path.stem).strip()
    title = title[:MAX_TITLE_LEN] or artifact_path.stem
    warnings = list((summary or {}).get("warnings") or [])
    record: dict[str, Any] = {
        "outputFile": rel,
        "originalName": original_name,
        "displayTitle": title,
        "engine": engine,
        "engineVersion": engine_version,
        "createdAt": created_at or _now_iso(),
        "elapsedSec": (
            round(float(elapsed_seconds), 2) if elapsed_seconds is not None else None
        ),
        "sizeBytes": artifact_path.stat().st_size if artifact_path.is_file() else None,
        "summary": summary,
        "warnings": warnings,
        "historical": False,
        "external": external,
    }
    if postprocess_report is not None:
        record["postprocess"] = postprocess_report
    with _INDEX_LOCK:
        data = _read_index(base)
        data["entries"] = [
            item for item in data["entries"] if item.get("outputFile") != rel
        ]
        data["entries"].append(record)
        data["ignored"] = [item for item in data["ignored"] if item != rel]
        _write_index(base, data)
    return record


def _historical_record(output_dir: Path, rel: str) -> dict[str, Any]:
    path = Path(output_dir) / rel
    stat = path.stat()
    created = datetime.fromtimestamp(stat.st_mtime).astimezone()
    return {
        "outputFile": rel,
        "originalName": "",
        "displayTitle": Path(rel).stem,
        "engine": "",
        "engineVersion": None,
        "createdAt": created.isoformat(timespec="seconds"),
        "elapsedSec": None,
        "sizeBytes": stat.st_size,
        "summary": None,
        "warnings": [],
        "historical": True,
        "external": False,
    }


def _scan_artifacts(output_dir: Path) -> list[str]:
    base = Path(output_dir)
    if not base.is_dir():
        return []
    base_res = base.resolve()
    found: list[str] = []
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        if path.name.startswith(".") or ".tmp-" in path.name:
            continue
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            continue
        try:
            rel = path.resolve().relative_to(base_res).as_posix()
            found.append(normalize_rel_path(rel))
        except (ValueError, CatalogError):
            continue
    found.sort()
    return found


def _public_entry(output_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    base = Path(output_dir).resolve()
    rel = str(record.get("outputFile", ""))
    entry = {
        "outputFile": rel,
        "originalName": record.get("originalName") or "",
        "displayTitle": record.get("displayTitle") or Path(rel).stem,
        "engine": record.get("engine") or "",
        "engineVersion": record.get("engineVersion"),
        "createdAt": record.get("createdAt"),
        "elapsedSec": record.get("elapsedSec"),
        "sizeBytes": record.get("sizeBytes"),
        "summary": record.get("summary"),
        "warnings": list(record.get("warnings") or []),
        "historical": bool(record.get("historical", False)),
        "exists": False,
    }
    try:
        target = resolve_artifact(base, rel)
    except (CatalogError, FileNotFoundError):
        return entry
    entry["exists"] = True
    entry["sizeBytes"] = target.stat().st_size
    return entry


def list_entries(output_dir: Path | str) -> list[dict[str, Any]]:
    """Return registered entries merged with unregistered historical artifacts."""
    base = Path(output_dir)
    with _INDEX_LOCK:
        data = _read_index(base)
        ignored = set(data.get("ignored") or [])
        records: dict[str, dict[str, Any]] = {}
        for item in data["entries"]:
            rel = str(item.get("outputFile", ""))
            try:
                normalized = normalize_rel_path(rel)
            except CatalogError:
                continue
            record = dict(item)
            record["outputFile"] = normalized
            records[normalized] = record
        for rel in _scan_artifacts(base):
            if rel in records or rel in ignored:
                continue
            records[rel] = _historical_record(base, rel)
        entries = [_public_entry(base, record) for record in records.values()]
    entries.sort(key=lambda item: (item.get("createdAt") or "", item["outputFile"]), reverse=True)
    return entries


def update_display_title(
    output_dir: Path | str,
    output_file: str,
    display_title: str,
) -> dict[str, Any]:
    base = Path(output_dir)
    rel = normalize_rel_path(output_file)
    title = (display_title or "").strip()
    if not title:
        raise CatalogError("display title cannot be empty")
    if len(title) > MAX_TITLE_LEN:
        raise CatalogError(f"display title too long (max {MAX_TITLE_LEN})")
    with _INDEX_LOCK:
        data = _read_index(base)
        existing: dict[str, Any] | None = None
        for item in data["entries"]:
            if item.get("outputFile") == rel:
                existing = item
                break
        if existing is None:
            try:
                target = resolve_artifact(base, rel)
            except (CatalogError, FileNotFoundError) as exc:
                raise FileNotFoundError(f"artifact not found: {rel}") from exc
            existing = _historical_record(base, rel)
            existing["sizeBytes"] = target.stat().st_size
            data["entries"].append(existing)
        existing["displayTitle"] = title
        data["ignored"] = [item for item in data["ignored"] if item != rel]
        _write_index(base, data)
        public = _public_entry(base, existing)
    public["displayTitle"] = title
    return public


def delete_entry(
    output_dir: Path | str,
    output_file: str,
    *,
    delete_file: bool = False,
) -> dict[str, Any]:
    base = Path(output_dir)
    rel = normalize_rel_path(output_file)
    with _INDEX_LOCK:
        data = _read_index(base)
        before = len(data["entries"])
        data["entries"] = [
            item for item in data["entries"] if item.get("outputFile") != rel
        ]
        removed_record = len(data["entries"]) != before
        file_deleted = False
        target: Path | None = None
        try:
            target = resolve_artifact(base, rel)
        except (CatalogError, FileNotFoundError):
            target = None
        if target is None and not removed_record:
            raise FileNotFoundError(f"artifact not found: {rel}")
        if delete_file and target is not None:
            target.unlink()
            file_deleted = True
        if target is not None and not file_deleted:
            if rel not in data["ignored"]:
                data["ignored"].append(rel)
        else:
            data["ignored"] = [item for item in data["ignored"] if item != rel]
        _write_index(base, data)
    if file_deleted:
        root_dir = base.resolve().parent
        linked_paths = [
            paths.source_media_path(root_dir, rel, suffix)
            for suffix in (".pdf", *paths.IMAGE_SUFFIXES)
        ]
        linked_paths.append(paths.backup_mxl_path(root_dir, rel))
        for linked in linked_paths:
            try:
                if linked.is_file():
                    linked.unlink(missing_ok=True)
            except OSError:
                pass
    return {"deleted": rel, "fileDeleted": file_deleted, "recordRemoved": removed_record}


def refresh_entry_summary(
    output_dir: Path | str,
    output_file: str,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """Update summary, warnings and file size after an in-place score edit."""
    base = Path(output_dir)
    rel = normalize_rel_path(output_file)
    with _INDEX_LOCK:
        target = resolve_artifact(base, rel)
        data = _read_index(base)
        existing: dict[str, Any] | None = None
        for item in data["entries"]:
            if item.get("outputFile") == rel:
                existing = item
                break
        if existing is None:
            existing = _historical_record(base, rel)
            data["entries"].append(existing)
        existing["summary"] = summary
        existing["warnings"] = list(summary.get("warnings") or [])
        existing["sizeBytes"] = target.stat().st_size
        existing["editedAt"] = _now_iso()
        data["ignored"] = [item for item in data["ignored"] if item != rel]
        _write_index(base, data)
        return _public_entry(base, existing)
