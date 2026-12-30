"""Shared data models for pdf2score."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import threading
from typing import Any, Callable


@dataclass(slots=True)
class EngineStatus:
    name: str
    installed: bool
    available: bool
    version: str | None = None
    executable: str | None = None
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EngineOptions:
    timeout_seconds: int = 600
    cancel_event: threading.Event | None = None
    on_progress: Callable[[str], None] | None = None
    sheets: tuple[str, ...] = ()


@dataclass(slots=True)
class EngineResult:
    engine: str
    version: str | None
    raw_xml: Path
    raw_format: str
    log_path: Path | None = None
    warnings: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0
    returncode: int = 0


@dataclass(slots=True)
class ConversionResult:
    job_id: str
    engine: str
    engine_version: str | None
    outputs: list[Path]
    verify_file: Path
    summary: dict[str, Any]
    log_path: Path
    work_dir: Path
    postprocess_report: dict[str, Any] | None = None
