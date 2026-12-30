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
from ..paths import (
    ensure_dir,
    terminate_process_tree,
    windows_no_window_kwargs,
    write_text_atomic,
)
from .base import EngineError, OmrEngine

_VERSION_RE = re.compile(r"Version:\s*([^\s]+)")
_JAVA_RE = re.compile(r"Java VM:\s*(.+)")
_SHEET_TOKEN_RE = re.compile(r"^\d+(?:-\d+)?$")
_SHEETS_RE = re.compile(r"\b(\d+)\s+sheets?\s+in\b", re.IGNORECASE)
_STEP_RE = re.compile(r"\[[^\]#]*#(\d+)\]\s+StepMonitoring\s+\d+\s+\|\s+([A-Z_]+)")
_STEP_PHASES = {
    "LOAD": "页面预处理",
    "BINARY": "页面预处理",
    "SCALE": "页面预处理",
    "GRID": "识别五线谱与谱号",
    "HEADERS": "识别五线谱与谱号",
    "STEM_SEEDS": "识别音符与符干",
    "BEAMS": "识别音符与符干",
    "LEDGERS": "识别音符与符干",
    "HEADS": "识别音符与符干",
    "STEMS": "识别音符与符干",
    "REDUCTION": "识别音符与符干",
    "CUE_BEAMS": "识别音符与符干",
    "TEXTS": "分析小节与和弦",
    "MEASURES": "分析小节与和弦",
    "CHORDS": "分析小节与和弦",
    "CURVES": "分析小节与和弦",
    "SYMBOLS": "解析符号与节奏",
    "LINKS": "解析符号与节奏",
    "RHYTHMS": "解析符号与节奏",
    "PAGE": "解析符号与节奏",
}


class _AudiverisProgressParser:
    """Map measured Audiveris 5.11.0 batch log lines into compact UI stages."""

    def __init__(self) -> None:
        self.total_sheets: int | None = None
        self._last_stage: str | None = None

    def feed(self, line: str) -> str | None:
        stage: str | None = None
        sheets_match = _SHEETS_RE.search(line)
        if sheets_match:
            try:
                self.total_sheets = int(sheets_match.group(1))
                stage = f"已加载 PDF（共 {self.total_sheets} 页），准备识别…"
            except ValueError:
                pass
        elif (step_match := _STEP_RE.search(line)) is not None:
            sheet = step_match.group(1)
            step = step_match.group(2)
            phase = _STEP_PHASES.get(step, step)
            if self.total_sheets:
                stage = f"第 {sheet}/{self.total_sheets} 页 · {phase}"
            else:
                stage = f"第 {sheet} 页 · {phase}"
        elif "Exporting sheet(s):" in line:
            stage = "正在导出 MusicXML…"
        elif "Score " in line and "exported to" in line:
            stage = "引擎导出完成…"

        if stage and stage != self._last_stage:
            self._last_stage = stage
            return stage
        return None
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

        if options.cancel_event is not None and options.cancel_event.is_set():
            write_text_atomic(log_path, "[cancelled by user]\n")
            raise EngineError(
                "ENGINE_CANCELLED",
                "转换任务已取消",
                log_path=log_path,
                details={"engine": self.name},
            )

        out_dir = job_path / "audiveris_out"
        ensure_dir(out_dir)
        args = [
            item.replace("{output_dir}", str(out_dir)).replace(
                "{input_pdf}", str(pdf_path)
            )
            for item in self.args_template
        ]
        if options.sheets:
            clean_sheets = [
                str(tok).strip()
                for tok in options.sheets
                if str(tok).strip() and _SHEET_TOKEN_RE.fullmatch(str(tok).strip())
            ]
            if clean_sheets:
                sheet_flags = ["-sheets", *clean_sheets]
                if "-transcribe" in args:
                    idx = args.index("-transcribe")
                    args[idx:idx] = sheet_flags
                else:
                    args.extend(sheet_flags)
        cmd = [str(exe), *args]
        header = f"$ {exe} {' '.join(args)}\n\n"
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                cmd,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(job_path),
                **windows_no_window_kwargs(),
            )
        except OSError as exc:
            write_text_atomic(log_path, header + f"[launch failed] {exc}\n")
            raise EngineError(
                "ENGINE_LAUNCH_FAILED",
                f"failed to launch Audiveris: {exc}",
                log_path=log_path,
            ) from exc

        chunks: list[str] = [header]
        parser = _AudiverisProgressParser()
        log_lock = threading.Lock()
        log_fh = open(log_path, "w", encoding="utf-8", errors="replace", newline="\n")
        log_fh.write(header)
        log_fh.flush()

        def _drain_stdout() -> None:
            stream = proc.stdout
            if stream is None:
                return
            try:
                for line in stream:
                    with log_lock:
                        chunks.append(line)
                        try:
                            log_fh.write(line)
                            log_fh.flush()
                        except Exception:
                            pass
                    stage = parser.feed(line)
                    if stage and options.on_progress is not None:
                        try:
                            options.on_progress(stage)
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        reader = threading.Thread(
            target=_drain_stdout, name="pdf2score-audiveris-log", daemon=True
        )
        reader.start()

        cancelled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if options.cancel_event is not None and options.cancel_event.is_set():
                    cancelled = True
                    terminate_process_tree(proc)
                    break
                if time.monotonic() - started > options.timeout_seconds:
                    timed_out = True
                    terminate_process_tree(proc)
                    break
                time.sleep(0.1)
            reader.join(timeout=3.0 if (cancelled or timed_out) else 5.0)
            if cancelled:
                with log_lock:
                    note = "\n[cancelled by user]\n"
                    chunks.append(note)
                    log_fh.write(note)
                    log_fh.flush()
            elif timed_out:
                with log_lock:
                    note = f"\n[timeout after {options.timeout_seconds}s]\n"
                    chunks.append(note)
                    log_fh.write(note)
                    log_fh.flush()
        finally:
            try:
                if proc.stdout is not None and not proc.stdout.closed:
                    proc.stdout.close()
            except Exception:
                pass
            try:
                log_fh.close()
            except Exception:
                pass

        if cancelled:
            raise EngineError(
                "ENGINE_CANCELLED",
                "转换任务已取消",
                log_path=log_path,
                details={"engine": self.name},
            )
        if timed_out:
            raise EngineError(
                "ENGINE_TIMEOUT",
                f"Audiveris timed out after {options.timeout_seconds}s",
                log_path=log_path,
                details={"engine": self.name, "timeout_seconds": options.timeout_seconds},
            )

        duration = time.monotonic() - started
        combined = "".join(chunks)
        returncode = proc.returncode if proc.returncode is not None else -1

        if returncode != 0:
            raise EngineError(
                "ENGINE_FAILED",
                f"Audiveris exited with code {returncode}",
                log_path=log_path,
                details={"engine": self.name, "returncode": returncode},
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
                details={"engine": self.name, "returncode": returncode},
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
            returncode=returncode,
        )
