"""homr adapter placeholder.

Step 2 follows route A (printed scores, Audiveris only). homr is intentionally
not installed; this class preserves the unified interface and returns a
structured ENGINE_NOT_INSTALLED error instead of a traceback.
"""

from __future__ import annotations

from pathlib import Path

from ..models import EngineOptions, EngineResult, EngineStatus
from .base import EngineError, OmrEngine


class HomrEngine(OmrEngine):
    name = "homr"

    def probe(self) -> EngineStatus:
        return EngineStatus(
            name=self.name,
            installed=False,
            available=False,
            version=None,
            executable=None,
            message="homr is not installed; Step 2 keeps the interface stub only (scanned-score route disabled)",
            details={"route": "A", "enabled": False},
        )

    def convert(
        self,
        pdf: Path,
        job_dir: Path,
        options: EngineOptions,
    ) -> EngineResult:
        raise EngineError(
            "ENGINE_NOT_INSTALLED",
            "homr is not installed; route A (printed scores, Audiveris) is active. Install and enable homr separately in a later step.",
            details={"engine": self.name, "enabled": False},
        )
