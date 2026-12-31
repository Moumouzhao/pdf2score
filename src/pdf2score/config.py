"""Load config/engines.toml, user settings and resolve external Audiveris.exe."""

from __future__ import annotations

import json
import os
import shutil
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from . import paths

DEFAULT_AUDIVERIS_EXE = Path(r"C:\Program Files\Audiveris\Audiveris.exe")
# Fallback only; config/engines.toml is authoritative. -force is intentionally
# omitted (it crashes Audiveris 5.11.0 on a fresh book).
DEFAULT_AUDIVERIS_ARGS = (
    "-batch",
    "-export",
    "-output",
    "{output_dir}",
    "-transcribe",
    "{input_pdf}",
)
LOG_TAIL_LIMIT = 40
AUDIVERIS_ENV = "PDF2SCORE_AUDIVERIS"
HOMR_ENV = "PDF2SCORE_HOMR"
DEFAULT_HOMR_ARGS = ("{input_file}",)
_SETTINGS_LOCK = threading.RLock()


@dataclass(slots=True)
class AppConfig:
    default_engine: str = "audiveris"
    timeout_seconds: int = 600
    log_tail_lines: int = LOG_TAIL_LIMIT
    audiveris_executable: str = str(DEFAULT_AUDIVERIS_EXE)
    audiveris_args: tuple[str, ...] = DEFAULT_AUDIVERIS_ARGS
    homr_enabled: bool = False
    homr_executable: str = ""
    homr_args: tuple[str, ...] = DEFAULT_HOMR_ARGS


def load_config(path: Path | str | None = None) -> AppConfig:
    config_path = Path(
        path or os.environ.get("PDF2SCORE_CONFIG") or paths.default_config_path()
    )
    if not config_path.is_file():
        return AppConfig()
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    general = raw.get("general", {})
    engines = raw.get("engines", {})
    aud = engines.get("audiveris", {})
    homr = engines.get("homr", {})
    args = aud.get("args") or DEFAULT_AUDIVERIS_ARGS
    homr_args = homr.get("args") or DEFAULT_HOMR_ARGS
    return AppConfig(
        default_engine=str(general.get("default_engine", "audiveris")),
        timeout_seconds=int(general.get("timeout_seconds", 600)),
        log_tail_lines=min(int(general.get("log_tail_lines", LOG_TAIL_LIMIT)), LOG_TAIL_LIMIT),
        audiveris_executable=str(aud.get("executable") or DEFAULT_AUDIVERIS_EXE),
        audiveris_args=tuple(str(item) for item in args),
        homr_enabled=bool(homr.get("enabled", False)),
        homr_executable=str(homr.get("executable") or ""),
        homr_args=tuple(str(item) for item in homr_args),
    )


# -- user settings (data_dir/config/settings.json) --------------------------
def _settings_file(data_dir: Path | str | None) -> Path:
    if data_dir is None:
        return paths.settings_path()
    return Path(data_dir) / "config" / "settings.json"


def load_settings(data_dir: Path | str | None = None) -> dict:
    with _SETTINGS_LOCK:
        path = _settings_file(data_dir)
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}


def save_settings(updates: Mapping, data_dir: Path | str | None = None) -> Path:
    with _SETTINGS_LOCK:
        path = _settings_file(data_dir)
        data = load_settings(data_dir)
        data.update(dict(updates))
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        return paths.write_text_atomic(path, text)


# -- Audiveris.exe discovery ------------------------------------------------
def standard_audiveris_paths(env: Mapping[str, str] | None = None) -> list[Path]:
    env = env if env is not None else os.environ
    local = env.get("LOCALAPPDATA")
    local_root = Path(local) if local else (Path.home() / "AppData" / "Local")
    return [
        Path(r"C:\Program Files\Audiveris\Audiveris.exe"),
        Path(r"C:\Program Files (x86)\Audiveris\Audiveris.exe"),
        local_root / "Programs" / "Audiveris" / "Audiveris.exe",
    ]


def _existing_file(candidate: str | Path | None) -> Path | None:
    if not candidate:
        return None
    text = str(candidate).strip().strip('"')
    if not text:
        return None
    path = Path(text).expanduser()
    if path.is_file():
        return path.resolve()
    return None


def resolve_audiveris_executable(
    config: AppConfig | None = None,
    *,
    data_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    which=None,
    standard_candidates: Iterable[Path] | None = None,
) -> tuple[Path | None, str]:
    """Return (path, source). Priority: settings > env > config > PATH > standard."""
    env = env if env is not None else os.environ
    # 1. explicit user setting in data_dir/config/settings.json
    settings = load_settings(data_dir)
    found = _existing_file(settings.get("audiveris_path"))
    if found is not None:
        return found, "settings"
    # dev/testing override
    found = _existing_file(env.get(AUDIVERIS_ENV))
    if found is not None:
        return found, "env"
    # 2. explicit path in config/engines.toml
    cfg = config if config is not None else load_config()
    found = _existing_file(cfg.audiveris_executable)
    if found is not None:
        return found, "config"
    # 3. PATH lookup
    which_fn = which or shutil.which
    for exe_name in ("Audiveris.exe", "Audiveris"):
        located = which_fn(exe_name)
        found = _existing_file(located)
        if found is not None:
            return found, "PATH"
    # 4. common Windows install directories
    candidates = (
        list(standard_candidates)
        if standard_candidates is not None
        else standard_audiveris_paths(env)
    )
    for candidate in candidates:
        found = _existing_file(candidate)
        if found is not None:
            return found, "standard"
    return None, "missing"


# -- homr.exe discovery -----------------------------------------------------
def standard_homr_paths(env: Mapping[str, str] | None = None) -> list[Path]:
    env = env if env is not None else os.environ
    local = env.get("LOCALAPPDATA")
    local_root = Path(local) if local else (Path.home() / "AppData" / "Local")
    candidates: list[Path] = []
    if not paths.is_frozen():
        candidates.append(paths.REPO_ROOT / ".venv-homr" / "Scripts" / "homr.exe")
    candidates.extend(
        [
            Path.home() / ".local" / "bin" / "homr.exe",
            local_root / "Programs" / "homr" / "homr.exe",
            local_root / "uv" / "tools" / "homr" / "Scripts" / "homr.exe",
        ]
    )
    return candidates


def resolve_homr_executable(
    config: AppConfig | None = None,
    *,
    data_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    which=None,
    standard_candidates: Iterable[Path] | None = None,
) -> tuple[Path | None, str]:
    """Return (path, source). Priority: settings > env > config > PATH > standard."""
    env = env if env is not None else os.environ
    # 1. explicit user setting in data_dir/config/settings.json
    settings = load_settings(data_dir)
    found = _existing_file(settings.get("homr_path"))
    if found is not None:
        return found, "settings"
    # dev/testing override
    found = _existing_file(env.get(HOMR_ENV))
    if found is not None:
        return found, "env"
    # 2. explicit path in config/engines.toml
    cfg = config if config is not None else load_config()
    found = _existing_file(cfg.homr_executable)
    if found is not None:
        return found, "config"
    # 3. PATH lookup
    which_fn = which or shutil.which
    for exe_name in ("homr.exe", "homr"):
        located = which_fn(exe_name)
        found = _existing_file(located)
        if found is not None:
            return found, "PATH"
    # 4. standard isolated install locations
    candidates = (
        list(standard_candidates)
        if standard_candidates is not None
        else standard_homr_paths(env)
    )
    for candidate in candidates:
        found = _existing_file(candidate)
        if found is not None:
            return found, "standard"
    return None, "missing"
