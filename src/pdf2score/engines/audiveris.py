"""Audiveris adapter, configured from measured 5.11.0 CLI behavior.

Verified on 2026-12-17 against Audiveris 5.11.0 (bundled runtime, Java 25):
  Audiveris.exe -version
  Audiveris.exe -help
  Audiveris.exe -batch -export -output <dir> -transcribe <input.pdf>

The batch command accepts PDF input and writes the .omr book plus exported
MusicXML artifacts under the -output directory.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from ..config import DEFAULT_AUDIVERIS_ARGS, DEFAULT_AUDIVERIS_EXE
from ..models import EngineOptions, EngineResult, EngineStatus
from ..paths import ensure_dir, windows_no_window_kwargs, write_text_atomic
from .base import EngineError, OmrEngine

_VERSION_RE = re.compile(r"Version:\s*([^\s]+)")
_JAVA_RE = re.compile(r"Java VM:\s*(.+)")
_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[str, int, int], tuple[float, EngineStatus]] = {}
_PROBE_FAIL_TTL = 30.0


def _clone_status(status: EngineStatus) -> EngineStatus:
    return EngineStatus(
        name=status.name,
        installed=status.installed,
        available=status.available,
        version=status.version,
        executable=status.executable,
        message=status.message,
        details=dict(status.details),
    )


def clear_probe_cache() -> None:
    """Clear the process-local Audiveris version probe cache."""
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class AudiverisEngine(OmrEngine):
    name = "audiveris"

    def __init__(
        self,
        executable: Path | str | None = None,
        args_template: Sequence[str] | None = None,
    ) -> None:
        self.executable = Path(executable or DEFAULT_AUDIVERIS_EXE)
        self.args_template = tuple(args_template or DEFAULT_AUDIVERIS_ARGS)

    def probe(self, *, force: bool = False) -> EngineStatus:
        exe = self.executable
        if not exe.is_file():
            return EngineStatus(
                name=self.name,
                installed=False,
                available=False,
                executable=str(exe),
                message="Audiveris executable not found",
            )
        cache_key: tuple[str, int, int] | None = None
        try:
            st = exe.stat()
            cache_key = (str(exe.resolve()), st.st_mtime_ns, st.st_size)
        except OSError:
            cache_key = None
        if not force and cache_key is not None:
            with _PROBE_LOCK:
                entry = _PROBE_CACHE.get(cache_key)
                if entry is not None:
                    ts, cached = entry
                    if cached.available or (time.monotonic() - ts < _PROBE_FAIL_TTL):
                        return _clone_status(cached)
        try:
            completed = subprocess.run(
                [str(exe), "-version"],
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                **windows_no_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            status = EngineStatus(
                name=self.name,
                installed=True,
                available=False,
                executable=str(exe),
                message=f"version probe failed: {exc}",
            )
            if cache_key is not None:
                with _PROBE_LOCK:
                    _PROBE_CACHE[cache_key] = (time.monotonic(), _clone_status(status))
            return status
        text = _as_text(completed.stdout) + "\n" + _as_text(completed.stderr)
        version_match = _VERSION_RE.search(text)
        java_match = _JAVA_RE.search(text)
        version = version_match.group(1) if version_match else None
        available = completed.returncode == 0 and version is not None
        details: dict[str, Any] = {
            "java_vm": java_match.group(1).strip() if java_match else None,
        }
        if not available:
            output_tail = (text or "").strip()[-300:]
            details["output_tail"] = output_tail
            details["returncode"] = completed.returncode
        status = EngineStatus(
            name=self.name,
            installed=True,
            available=available,
            version=version,
            executable=str(exe),
            message="ok" if available else f"version probe failed (rc={completed.returncode})",
            details=details,
        )
        if cache_key is not None:
            with _PROBE_LOCK:
                _PROBE_CACHE[cache_key] = (time.monotonic(), _clone_status(status))
        return status

    def convert(
        self,
        pdf: Path,
        job_dir: Path,
        options: EngineOptions | None = None,
    ) -> EngineResult:
        pdf_path = Path(pdf).resolve()
        job_path = Path(job_dir).resolve()
        ensure_dir(job_path)
        options = options or EngineOptions()
        log_path = job_path / "engine_run.log"
        exe = self.executable

        if not exe.is_file():
            message = f"Audiveris executable not found: {exe}"
            write_text_atomic(log_path, message + "\n")
            raise EngineError(
                "ENGINE_NOT_INSTALLED",
                message,
                log_path=log_path,
                details={"engine": self.name, "executable": str(exe)},
            )
        if not pdf_path.is_file():
            message = f"staged PDF not found: {pdf_path}"
            write_text_atomic(log_path, message + "\n")
            raise EngineError("INPUT_NOT_FOUND", message, log_path=log_path)

        out_dir = job_path / "audiveris_out"
        ensure_dir(out_dir)
        args = [
            item.replace("{output_dir}", str(out_dir)).replace(
                "{input_pdf}", str(pdf_path)
            )
            for item in self.args_template
        ]
        cmd = [str(exe), *args]
        header = f"$ {exe} {' '.join(args)}\n\n"
        started = time.monotonic()
        try:
            completed = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=options.timeout_seconds,
                cwd=str(job_path),
                **windows_no_window_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            output = _as_text(exc.stdout) + "\n" + _as_text(exc.stderr)
            write_text_atomic(
                log_path,
                header
                + f"[timeout after {options.timeout_seconds}s]\n"
                + output,
            )
            raise EngineError(
                "ENGINE_TIMEOUT",
                f"Audiveris timed out after {options.timeout_seconds}s",
                log_path=log_path,
                details={"engine": self.name, "timeout_seconds": options.timeout_seconds},
            ) from exc
        except OSError as exc:
            write_text_atomic(log_path, header + f"[launch failed] {exc}\n")
            raise EngineError(
                "ENGINE_LAUNCH_FAILED",
                f"failed to launch Audiveris: {exc}",
                log_path=log_path,
            ) from exc

        duration = time.monotonic() - started
        combined = header + _as_text(completed.stdout) + _as_text(completed.stderr)
        write_text_atomic(log_path, combined)

        if completed.returncode != 0:
            raise EngineError(
                "ENGINE_FAILED",
                f"Audiveris exited with code {completed.returncode}",
                log_path=log_path,
                details={"engine": self.name, "returncode": completed.returncode},
            )

        candidates = [
            item
            for item in list(out_dir.rglob("*.mxl")) + list(out_dir.rglob("*.musicxml"))
            if item.is_file()
        ]
        if not candidates:
            raise EngineError(
                "ENGINE_NO_OUTPUT",
                "Audiveris finished but exported no MusicXML (.mxl/.musicxml)",
                log_path=log_path,
                details={"engine": self.name, "returncode": completed.returncode},
            )
        candidates.sort(
            key=lambda item: (
                1 if item.suffix.lower() == ".mxl" else 0,
                item.stat().st_mtime,
            ),
            reverse=True,
        )
        raw_xml = candidates[0]
        version_match = _VERSION_RE.search(combined)
        version = (
            version_match.group(1)
            if version_match
            else self.probe(force=False).version
        )
        return EngineResult(
            engine=self.name,
            version=version,
            raw_xml=raw_xml,
            raw_format=raw_xml.suffix.lower().lstrip("."),
            log_path=log_path,
            duration_seconds=duration,
            returncode=completed.returncode,
        )
