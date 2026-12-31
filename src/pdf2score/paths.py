"""Path, staging, atomic-write and log-tail helpers.

All Windows path handling goes through pathlib; input PDFs are staged to an
ASCII-only work directory before being handed to OMR engines.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR_NAME = "pdf2score"
DATA_DIR_ENV = "PDF2SCORE_DATA_DIR"


def ensure_dir(path: Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


# -- runtime directories (dev vs PyInstaller frozen) ------------------------
def is_frozen() -> bool:
    """True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Read-only resource root (static/, config/engines.toml)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
    return REPO_ROOT


def static_dir() -> Path:
    if is_frozen():
        return resource_dir() / APP_DIR_NAME / "static"
    return Path(__file__).resolve().parent / "static"


def default_config_path() -> Path:
    return resource_dir() / "config" / "engines.toml"


def data_dir() -> Path:
    """Writable data root: env override > frozen LOCALAPPDATA > repo root."""
    override = os.environ.get(DATA_DIR_ENV)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    if is_frozen():
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        return base / APP_DIR_NAME
    return REPO_ROOT


def output_dir() -> Path:
    return data_dir() / "output"


def work_dir() -> Path:
    return data_dir() / "work"


def logs_dir() -> Path:
    return data_dir() / "logs"


def config_dir() -> Path:
    return data_dir() / "config"


def sources_dir() -> Path:
    return data_dir() / "sources"


def backups_dir() -> Path:
    return data_dir() / "backups"


def artifact_key(rel_path: str) -> str:
    """Return a stable ASCII hash key for a relative output artifact path."""
    normalized = str(rel_path).replace("\\", "/").strip()
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


def find_source_media(root: Path | str, rel_path: str) -> tuple[Path | None, str]:
    """Return ``(path, kind)`` for stored source media (``'pdf'``, ``'image'``, or ``''``)."""
    base = Path(root) / "sources"
    key = artifact_key(rel_path)
    pdf_path = base / f"{key}.pdf"
    if pdf_path.is_file():
        return pdf_path, "pdf"
    for suffix in IMAGE_SUFFIXES:
        img_path = base / f"{key}{suffix}"
        if img_path.is_file():
            return img_path, "image"
    return None, ""


def source_media_path(root: Path | str, rel_path: str, suffix: str) -> Path:
    """Return the stored source media path associated with an output artifact."""
    norm = (suffix or ".pdf").lower()
    if norm == ".jpeg":
        norm = ".jpg"
    if norm not in (".pdf", *IMAGE_SUFFIXES):
        norm = ".pdf"
    return Path(root) / "sources" / f"{artifact_key(rel_path)}{norm}"


def source_pdf_path(root: Path | str, rel_path: str) -> Path:
    """Return the stored source PDF path associated with an output artifact."""
    return source_media_path(root, rel_path, ".pdf")


def backup_mxl_path(root: Path | str, rel_path: str) -> Path:
    """Return the pre-edit backup artifact path for an output artifact."""
    return Path(root) / "backups" / f"{artifact_key(rel_path)}.orig.mxl"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def last_run_log() -> Path:
    return logs_dir() / "last_run.log"


def desktop_log() -> Path:
    return logs_dir() / "desktop.log"


def ensure_data_dirs() -> Path:
    """Create output/, work/, logs/, config/, sources/, backups/ under data dir."""
    base = data_dir()
    for sub in ("output", "work", "logs", "config", "sources", "backups"):
        ensure_dir(base / sub)
    return base


def new_job_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(4)}"


def safe_ascii_stem(stem: str, max_len: int = 64) -> str:
    """Return an ASCII-safe filename stem; Chinese-only names get a short hash."""
    ascii_text = (
        unicodedata.normalize("NFKD", stem)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._-")
    if cleaned:
        result = cleaned[:max_len].rstrip("._-")
        if result:
            return result
    digest = hashlib.sha1(stem.encode("utf-8")).hexdigest()[:8]
    return f"score-{digest}"


_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def natural_stem(stem: str, max_len: int = 100) -> str:
    """Return a user-facing filename stem based on the original name.

    Keeps Chinese characters and spaces; strips characters Windows forbids in
    file names and falls back to the ASCII-safe hash stem when nothing remains.
    """
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem or "")
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    if not text:
        return safe_ascii_stem(stem or "score")
    if text.upper() in _WINDOWS_RESERVED:
        text = "_" + text
    if len(text) > max_len:
        text = text[:max_len].rstrip(". ")
    return text or safe_ascii_stem(stem or "score")


IMAGE_SUFFIXES: tuple[str, ...] = (".png", ".jpg", ".jpeg")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def stage_input_pdf(pdf_path: Path | str, job_dir: Path | str) -> Path:
    """Validate and copy a PDF to <job_dir>/input.pdf (ASCII path)."""
    return stage_input_file(pdf_path, job_dir, allow_images=False)


def stage_input_file(
    input_path: Path | str,
    job_dir: Path | str,
    *,
    allow_images: bool = False,
) -> Path:
    """Validate and copy a PDF (or PNG/JPG image when enabled) to <job_dir>/input.<ext>."""
    src = Path(input_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"input file not found: {src}")
    suffix = src.suffix.lower()
    if suffix == ".pdf":
        with src.open("rb") as handle:
            head = handle.read(5)
        if head != b"%PDF-":
            raise ValueError(f"input file does not start with %PDF-: {src.name}")
        dest_name = "input.pdf"
    elif allow_images and suffix == ".png":
        with src.open("rb") as handle:
            head = handle.read(8)
        if head != _PNG_MAGIC:
            raise ValueError(f"input file is not a valid PNG image: {src.name}")
        dest_name = "input.png"
    elif allow_images and suffix in (".jpg", ".jpeg"):
        with src.open("rb") as handle:
            head = handle.read(3)
        if head != _JPEG_MAGIC:
            raise ValueError(f"input file is not a valid JPEG image: {src.name}")
        dest_name = "input.jpg"
    elif allow_images:
        raise ValueError(f"input must be a .pdf, .png, .jpg, or .jpeg file: {src.name}")
    else:
        raise ValueError(f"input must be a .pdf file: {src.name}")
    dest = Path(job_dir) / dest_name
    ensure_dir(dest.parent)
    shutil.copy2(src, dest)
    return dest


def copy_to_target(src: Path | str, dest: Path | str) -> Path:
    """Copy a finished artifact to its (possibly Chinese/space) target path."""
    src_path = Path(src).resolve()
    dest_path = Path(dest).expanduser().resolve()
    if src_path == dest_path:
        return dest_path
    ensure_dir(dest_path.parent)
    tmp = dest_path.with_name(f"{dest_path.name}.tmp-{secrets.token_hex(3)}")
    try:
        shutil.copy2(src_path, tmp)
        os.replace(tmp, dest_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest_path


def tail_lines(text: str, limit: int = 40) -> list[str]:
    if limit <= 0:
        return []
    return text.splitlines()[-limit:]


def write_text_atomic(path: Path | str, text: str) -> Path:
    dest = Path(path)
    ensure_dir(dest.parent)
    tmp = dest.with_name(f"{dest.name}.tmp-{secrets.token_hex(3)}")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest


def read_text(path: Path | str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def windows_no_window_kwargs() -> dict[str, int]:
    """Return subprocess kwargs suppressing console windows on Windows."""
    if os.name == "nt":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flag:
            return {"creationflags": flag}
    return {}


def terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Terminate a subprocess and its descendant tree (best effort)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                shell=False,
                capture_output=True,
                timeout=10,
                **windows_no_window_kwargs(),
            )
        except Exception:
            pass
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def _path_size_bytes(target: Path) -> int:
    try:
        if target.is_file() or target.is_symlink():
            return target.stat().st_size
        if target.is_dir():
            total = 0
            for item in target.rglob("*"):
                try:
                    if item.is_file():
                        total += item.stat().st_size
                except OSError:
                    continue
            return total
    except OSError:
        return 0
    return 0


def cleanup_path_quiet(path: Path | str | None) -> int:
    """Delete a file or directory quietly and return freed byte estimate."""
    if path is None:
        return 0
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return 0
    freed = _path_size_bytes(target)
    try:
        if target.is_file() or target.is_symlink():
            target.unlink(missing_ok=True)
        else:
            shutil.rmtree(target, ignore_errors=True)
    except OSError:
        return 0
    return freed


_JOB_DIR_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")


def prune_work_dirs(
    work_root: Path | str,
    *,
    keep: int = 10,
    exclude: set[str] | None = None,
) -> tuple[int, int]:
    """Remove oldest job work directories beyond ``keep``.

    Only direct child directories matching ``YYYYMMDDTHHMMSSZ-<8hex>`` are
    eligible; ``web_uploads`` and other files are never touched.
    """
    base = Path(work_root)
    if not base.is_dir():
        return 0, 0
    excluded = set(exclude or ())
    try:
        job_dirs = [
            item
            for item in base.iterdir()
            if item.is_dir() and _JOB_DIR_RE.fullmatch(item.name)
        ]
    except OSError:
        return 0, 0
    job_dirs.sort(key=lambda item: item.name, reverse=True)
    keep_count = max(0, int(keep))
    removed = 0
    freed = 0
    for item in job_dirs[keep_count:]:
        if item.name in excluded:
            continue
        size = cleanup_path_quiet(item)
        if not item.exists():
            removed += 1
            freed += size
    return removed, freed
