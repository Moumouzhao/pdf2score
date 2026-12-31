"""Unified OMR engine registry shared by CLI and Web layers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import (
    AppConfig,
    load_config,
    resolve_audiveris_executable,
    resolve_homr_executable,
)
from .audiveris import AudiverisEngine
from .base import OmrEngine
from .homr import HomrEngine

ENGINE_NAMES: tuple[str, ...] = ("audiveris", "homr")


def list_engine_names() -> tuple[str, ...]:
    """Return the registered engine names in display order."""
    return ENGINE_NAMES


def build_engine(
    name: str,
    config: AppConfig | None = None,
    *,
    data_dir: Path | str | None = None,
) -> OmrEngine:
    """Instantiate a registered OMR engine adapter."""
    key = (name or "").strip().lower()
    cfg = config if config is not None else load_config()
    if key == "audiveris":
        resolved, _ = resolve_audiveris_executable(cfg, data_dir=data_dir)
        executable = resolved or cfg.audiveris_executable
        return AudiverisEngine(executable, cfg.audiveris_args)
    if key == "homr":
        resolved, _ = resolve_homr_executable(cfg, data_dir=data_dir)
        return HomrEngine(resolved, cfg.homr_args)
    raise ValueError(f"unknown engine: {name}")


def probe_all_engines(
    config: AppConfig | None = None,
    *,
    data_dir: Path | str | None = None,
    force_probe: bool = False,
) -> list[dict[str, Any]]:
    """Probe all registered engines and return JSON-ready status dicts."""
    cfg = config if config is not None else load_config()
    statuses: list[dict[str, Any]] = []
    for name in ENGINE_NAMES:
        if name == "audiveris":
            resolved, source = resolve_audiveris_executable(cfg, data_dir=data_dir)
            executable = resolved or cfg.audiveris_executable
            status = (
                AudiverisEngine(executable, cfg.audiveris_args)
                .probe(force=force_probe)
                .to_dict()
            )
            status["resolvedPath"] = str(resolved) if resolved else None
            status["source"] = source
            if resolved is None:
                status["message"] = "Audiveris executable not detected"
        elif name == "homr":
            resolved, source = resolve_homr_executable(cfg, data_dir=data_dir)
            status = (
                HomrEngine(resolved, cfg.homr_args)
                .probe(force=force_probe)
                .to_dict()
            )
            status["resolvedPath"] = str(resolved) if resolved else None
            status["source"] = source
            if resolved is None:
                status["message"] = "homr executable not detected"
        else:
            status = build_engine(name, cfg, data_dir=data_dir).probe().to_dict()
        statuses.append(status)
    return statuses
