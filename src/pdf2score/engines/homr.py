"""External homr adapter for scanned/photo PDF and image sheet music.

Verified on 2026-12-30 against homr 1.0.0 installed in an isolated venv
(.venv-homr, CPU ONNX Runtime):
  homr.exe --help
  homr.exe <input_file>

homr is AGPL-3.0 and depends on OpenCV/ONNX Runtime/models, so it MUST remain
an external user-installed subprocess and must never be bundled into
dist/pdf2score/.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from ..config import DEFAULT_HOMR_ARGS
from ..models import EngineOptions, EngineResult, EngineStatus
from ..paths import (
    ensure_dir,
    terminate_process_tree,
    windows_no_window_kwargs,
    write_text_atomic,
)
from .base import EngineError, OmrEngine

_DIST_VERSION_RE = re.compile(r"^Version:\s*(.+)$", re.MULTILINE)
_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[str, int, int], tuple[float, EngineStatus]] = {}
_PROBE_FAIL_TTL = 30.0
_PROBE_TIMEOUT_SECONDS = 45


class _HomrProgressParser:
    """Map real homr stdout/stderr lines into concise UI stages."""

    def __init__(self) -> None:
        self._last_stage: str | None = None

    def feed(self, line: str) -> str | None:
        text = line.strip()
        if not text:
            return None
        low = text.lower()
        stage: str | None = None
        if "downloading " in low and "model" in low:
            stage = "首次运行：正在下载 ONNX 模型权重…"
        elif low.startswith("downloading "):
            stage = "正在下载模型权重…"
        elif "creating bounds for noteheads" in low:
            stage = "识别音符符头…"
        elif "creating bounds for staff" in low or "detecting staff" in low:
            stage = "识别五线谱线…"
        elif "creating bounds for clefs" in low:
            stage = "识别谱号与调号…"
        elif "creating bounds for stems" in low:
            stage = "识别符干与休止符…"
        elif "staffs " in low and "from the top" in low:
            stage = "分析大谱表与声部关系…"
        elif "merging " in low and "files:" in low:
            stage = "正在加载并排队识别页面…"
        elif "finished " in low:
            stage = "单页识别完成，继续处理…"
        elif "saved the generated musicxml" in low:
            stage = "已生成 MusicXML，准备质检…"
        elif "init finished" in low:
            stage = "模型初始化完成…"

        if stage and stage != self._last_stage:
            self._last_stage = stage
            return stage
        return None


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
    """Clear the process-local homr probe cache."""
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _read_installed_version(exe: Path) -> str | None:
    """Read homr version from adjacent venv dist-info/METADATA (zero subprocess)."""
    try:
        site_packages = exe.resolve().parent.parent / "Lib" / "site-packages"
        if not site_packages.is_dir():
            return None
        for meta in sorted(site_packages.glob("homr-*.dist-info/METADATA")):
            try:
                text = meta.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            match = _DIST_VERSION_RE.search(text)
            if match:
                return match.group(1).strip()
    except OSError:
        return None
    return None


class HomrEngine(OmrEngine):
    name = "homr"

    def __init__(
        self,
        executable: Path | str | None = None,
        args_template: Sequence[str] | None = None,
    ) -> None:
        raw = str(executable).strip() if executable is not None else ""
        self.executable: Path | None = Path(raw) if raw else None
        self.args_template = tuple(args_template or DEFAULT_HOMR_ARGS)

    def probe(self, *, force: bool = False) -> EngineStatus:
        exe = self.executable
        if exe is None or not exe.is_file():
            return EngineStatus(
                name=self.name,
                installed=False,
                available=False,
                executable=str(exe) if exe is not None else None,
                message="homr executable not detected",
                details={"enabled": True},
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
                [str(exe), "--help"],
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_PROBE_TIMEOUT_SECONDS,
                **windows_no_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            status = EngineStatus(
                name=self.name,
                installed=True,
                available=False,
                executable=str(exe),
                message=f"homr probe failed: {exc}",
            )
            if cache_key is not None:
                with _PROBE_LOCK:
                    _PROBE_CACHE[cache_key] = (time.monotonic(), _clone_status(status))
            return status

        text = _as_text(completed.stdout) + "\n" + _as_text(completed.stderr)
        low = text.lower()
        available = completed.returncode == 0 and (
            "homr" in low or "homer" in low or "musicxml" in low
        )
        version = _read_installed_version(exe) if available else None
        details: dict[str, Any] = {"enabled": True, "supports_images": True}
        if not available:
            details["output_tail"] = (text or "").strip()[-300:]
            details["returncode"] = completed.returncode
        status = EngineStatus(
            name=self.name,
            installed=True,
            available=available,
            version=version,
            executable=str(exe),
            message="ok" if available else f"homr probe failed (rc={completed.returncode})",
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
        input_path = Path(pdf).resolve()
        job_path = Path(job_dir).resolve()
        ensure_dir(job_path)
        options = options or EngineOptions()
        log_path = job_path / "engine_run.log"
        exe = self.executable

        if exe is None or not exe.is_file():
            message = (
                "homr is not installed. Install it externally (for example: "
                'uv tool install "homr[cpu]") or configure homr.exe in settings.'
            )
            write_text_atomic(log_path, f"ENGINE_NOT_INSTALLED: {message}\n")
            raise EngineError(
                "ENGINE_NOT_INSTALLED",
                message,
                log_path=log_path,
                details={"engine": self.name, "executable": str(exe) if exe else None},
            )
        if not input_path.is_file():
            message = f"staged input file not found: {input_path}"
            write_text_atomic(log_path, message + "\n")
            raise EngineError("INPUT_NOT_FOUND", message, log_path=log_path)
        if options.sheets:
            message = "homr 暂不支持按页码筛选，请清空页码栏后整本转换"
            write_text_atomic(log_path, message + "\n")
            raise EngineError(
                "UNSUPPORTED_OPTION",
                message,
                log_path=log_path,
                details={"engine": self.name, "option": "sheets"},
            )
        if options.cancel_event is not None and options.cancel_event.is_set():
            write_text_atomic(log_path, "[cancelled by user]\n")
            raise EngineError(
                "ENGINE_CANCELLED",
                "转换任务已取消",
                log_path=log_path,
                details={"engine": self.name},
            )

        # Copy input into isolated homr_out/ so rendered page PNGs and
        # <stem>.musicxml stay contained in the job directory.
        out_dir = job_path / "homr_out"
        ensure_dir(out_dir)
        work_input = out_dir / input_path.name
        if input_path != work_input:
            shutil.copy2(input_path, work_input)

        args = [
            item.replace("{input_file}", str(work_input)).replace(
                "{input_pdf}", str(work_input)
            )
            for item in self.args_template
        ]
        cmd = [str(exe), *args]
        header = f"$ {exe} {' '.join(args)}\n\n"
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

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
                cwd=str(out_dir),
                env=env,
                **windows_no_window_kwargs(),
            )
        except OSError as exc:
            write_text_atomic(log_path, header + f"[launch failed] {exc}\n")
            raise EngineError(
                "ENGINE_LAUNCH_FAILED",
                f"failed to launch homr: {exc}",
                log_path=log_path,
            ) from exc

        chunks: list[str] = [header]
        parser = _HomrProgressParser()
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
            target=_drain_stdout, name="pdf2score-homr-log", daemon=True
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
                f"homr timed out after {options.timeout_seconds}s",
                log_path=log_path,
                details={"engine": self.name, "timeout_seconds": options.timeout_seconds},
            )

        duration = time.monotonic() - started
        combined = "".join(chunks)
        returncode = proc.returncode if proc.returncode is not None else -1

        if returncode != 0:
            if "no staffs found" in combined.lower():
                raise EngineError(
                    "ENGINE_FAILED",
                    "homr 未检测到五线谱，请确认乐谱图片/PDF 清晰完整",
                    log_path=log_path,
                    details={"engine": self.name, "returncode": returncode},
                )
            raise EngineError(
                "ENGINE_FAILED",
                f"homr exited with code {returncode}",
                log_path=log_path,
                details={"engine": self.name, "returncode": returncode},
            )

        expected = out_dir / f"{work_input.stem}.musicxml"
        candidates = [
            item
            for item in list(out_dir.rglob("*.musicxml")) + list(out_dir.rglob("*.mxl"))
            if item.is_file()
        ]
        if not candidates:
            raise EngineError(
                "ENGINE_NO_OUTPUT",
                "homr finished but exported no MusicXML (.musicxml/.mxl)",
                log_path=log_path,
                details={"engine": self.name, "returncode": returncode},
            )
        candidates.sort(
            key=lambda item: (
                1 if item == expected else 0,
                1 if item.suffix.lower() == ".musicxml" else 0,
                item.stat().st_mtime,
            ),
            reverse=True,
        )
        raw_xml = candidates[0]
        return EngineResult(
            engine=self.name,
            version=_read_installed_version(exe),
            raw_xml=raw_xml,
            raw_format=raw_xml.suffix.lower().lstrip("."),
            log_path=log_path,
            duration_seconds=duration,
            returncode=returncode,
        )
