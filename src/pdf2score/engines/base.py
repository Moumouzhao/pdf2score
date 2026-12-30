"""Unified OMR engine adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..models import EngineOptions, EngineResult, EngineStatus


class EngineError(RuntimeError):
    """Structured engine failure with a stable code and optional log path."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        log_path: Path | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.log_path = Path(log_path) if log_path else None
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "log": str(self.log_path) if self.log_path else None,
            "details": self.details,
        }


class OmrEngine(ABC):
    """Common protocol implemented by Audiveris and the homr stub."""

    name: str = "base"

    @abstractmethod
    def probe(self) -> EngineStatus:
        """Report whether the engine is installed/available."""

    @abstractmethod
    def convert(
        self,
        pdf: Path,
        job_dir: Path,
        options: EngineOptions,
    ) -> EngineResult:
        """Run OMR on a staged PDF and return the raw MusicXML path."""
