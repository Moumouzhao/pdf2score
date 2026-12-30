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


def settings_path() -> Path:
    return config_dir() / "settings.json"


def last_run_log() -> Path:
    return logs_dir() / "last_run.log"


def desktop_log() -> Path:
    return logs_dir() / "desktop.log"


def ensure_data_dirs() -> Path:
    """Create output/, work/, logs/, config/ under the active data dir."""
    base = data_dir()
    for sub in ("output", "work", "logs", "config"):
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


def stage_input_pdf(pdf_path: Path | str, job_dir: Path | str) -> Path:
    """Validate and copy a PDF to <job_dir>/input.pdf (ASCII path)."""
    src = Path(pdf_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"input PDF not found: {src}")
    if src.suffix.lower() != ".pdf":
        raise ValueError(f"input must be a .pdf file: {src.name}")
    dest = Path(job_dir) / "input.pdf"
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
