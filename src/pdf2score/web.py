"""Local-only web UI (FastAPI) for pdf2score.

The web layer never launches OMR engines directly: every conversion goes
through ``pdf2score.pipeline.convert_pdf`` with a single serial background
worker so ``logs/last_run.log`` and memory use stay predictable.
"""

from __future__ import annotations

import os
import queue
import re
import socket
import subprocess
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai_assist, catalog, paths, pipeline, preprocess, score_editor
from .catalog import CatalogError
from .config import (
    LOG_TAIL_LIMIT,
    load_config,
    load_settings,
    resolve_audiveris_executable,
    resolve_homr_executable,
    save_settings,
)
from .engines.base import EngineError
from .engines.registry import build_engine, list_engine_names, probe_all_engines
from .models import ConversionResult
from .paths import cleanup_path_quiet, ensure_dir, new_job_id, prune_work_dirs, read_text, tail_lines
from .postprocess import PostprocessOptions

REPO_ROOT = pipeline.REPO_ROOT
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_RETAINED_JOBS = 100
LOG_TAIL_LIMIT = min(LOG_TAIL_LIMIT, 40)
ALLOWED_ENGINES = list_engine_names()
ALLOWED_CONFLICTS = ("overwrite", "rename")
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _extract_hostname(raw_value: str) -> str:
    text = (raw_value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        return (urlparse(text).hostname or "").lower()
    except ValueError:
        return ""


def engine_statuses(
    config: Any | None = None,
    data_dir: Path | None = None,
    *,
    force_probe: bool = False,
) -> list[dict[str, Any]]:
    return probe_all_engines(config, data_dir=data_dir, force_probe=force_probe)


@dataclass
class Job:
    id: str
    engine: str
    original_name: str
    input_path: Path
    conflict: str = "overwrite"
    sheets: tuple[str, ...] = ()
    auto_fix: bool = False
    merge_parts: bool = True
    default_tempo: int | None = None
    upload_dir: Path | None = None
    status: str = "queued"
    stage: str = "排队中"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    elapsed_sec: float = 0.0
    engine_version: str | None = None
    summary: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    outputs: list[dict[str, str]] = field(default_factory=list)
    output_file: str | None = None
    error: dict[str, Any] | None = None
    log_tail: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False


class JobManager:
    """Serial single-worker conversion queue backed by pipeline.convert_pdf."""

    def __init__(
        self,
        root: Path,
        convert_fn: Callable[..., ConversionResult] | None = None,
    ) -> None:
        self.root = Path(root)
        self.convert_fn = convert_fn or pipeline.convert_pdf
        self.output_dir = self.root / "output"
        self.logs_dir = self.root / "logs"
        self.work_dir = self.root / "work"
        self.uploads_dir = self.work_dir / "web_uploads"
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._active_job_id: str | None = None
        self._shutdown_event = threading.Event()
        self._queue: queue.Queue[str] = queue.Queue(maxsize=16)
        self._worker = threading.Thread(
            target=self._worker_loop, name="pdf2score-worker", daemon=True
        )
        self._worker.start()

    # -- public API -------------------------------------------------------
    def _prune_finished_jobs_locked(self) -> None:
        if len(self._jobs) <= MAX_RETAINED_JOBS:
            return
        terminal = [
            job
            for job in self._jobs.values()
            if job.status in ("succeeded", "failed", "cancelled")
        ]
        terminal.sort(key=lambda item: item.created_at)
        overflow = len(self._jobs) - MAX_RETAINED_JOBS
        for job in terminal[:overflow]:
            self._jobs.pop(job.id, None)

    def submit(
        self,
        input_path: Path,
        original_name: str,
        engine: str,
        *,
        upload_dir: Path | None = None,
        conflict: str = "overwrite",
        sheets: tuple[str, ...] = (),
        auto_fix: bool = False,
        merge_parts: bool = True,
        default_tempo: int | None = None,
    ) -> Job:
        job_id = new_job_id()
        job = Job(
            id=job_id,
            engine=engine,
            original_name=original_name,
            input_path=Path(input_path),
            conflict=conflict,
            sheets=tuple(sheets),
            auto_fix=bool(auto_fix),
            merge_parts=bool(merge_parts),
            default_tempo=default_tempo,
            upload_dir=Path(upload_dir) if upload_dir is not None else None,
        )
        with self._lock:
            self._jobs[job_id] = job
            self._prune_finished_jobs_locked()
        try:
            self._queue.put_nowait(job_id)
        except queue.Full as exc:
            with self._lock:
                self._jobs.pop(job_id, None)
            raise HTTPException(
                status_code=429,
                detail={"code": "QUEUE_FULL", "message": "任务队列已满，请稍后再试"},
            ) from exc
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def snapshot(self, job: Job) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked(job)

    def _snapshot_locked(self, job: Job) -> dict[str, Any]:
        status = job.status
        started = job.started_at
        finished = job.finished_at
        if finished is not None and started is not None:
            elapsed = job.elapsed_sec
        elif started is not None:
            elapsed = time.time() - started
        else:
            elapsed = 0.0
        return {
            "jobId": job.id,
            "engine": job.engine,
            "engineVersion": job.engine_version,
            "originalName": job.original_name,
            "conflict": job.conflict,
            "status": status,
            "stage": job.stage,
            "elapsedSec": round(elapsed, 1),
            "summary": job.summary,
            "warnings": list(job.warnings),
            "outputs": list(job.outputs),
            "outputFile": job.output_file,
            "error": job.error,
            "logTail": list(job.log_tail),
            "logTailLimit": LOG_TAIL_LIMIT,
        }

    def list_snapshots(self, limit: int = 30) -> dict[str, Any]:
        with self._lock:
            jobs = sorted(
                self._jobs.values(), key=lambda item: item.created_at, reverse=True
            )
            active = sum(1 for item in jobs if item.status == "running")
            queued = sum(1 for item in jobs if item.status == "queued")
            items = [self._snapshot_locked(job) for job in jobs[: max(1, limit)]]
        return {
            "jobs": items,
            "activeCount": active,
            "queuedCount": queued,
            "total": len(items),
        }

    def cancel(self, job_id: str) -> tuple[dict[str, Any] | None, bool]:
        cleanup_dir: Path | None = None
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None, False
            if job.status in ("succeeded", "failed", "cancelled"):
                return self._snapshot_locked(job), True
            job.cancelled = True
            job.cancel_event.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.stage = "已取消"
                job.finished_at = time.time()
                job.elapsed_sec = 0.0
                cleanup_dir = job.upload_dir
                job.upload_dir = None
            else:
                job.stage = "正在取消…"
            snap = self._snapshot_locked(job)
        if cleanup_dir is not None:
            cleanup_path_quiet(cleanup_dir)
        return snap, False

    def shutdown(self, timeout: float = 4.0) -> None:
        self._shutdown_event.set()
        cleanup_dirs: list[Path] = []
        with self._lock:
            for job in self._jobs.values():
                if job.status == "queued":
                    job.cancelled = True
                    job.cancel_event.set()
                    job.status = "cancelled"
                    job.stage = "已取消"
                    job.finished_at = time.time()
                    if job.upload_dir is not None:
                        cleanup_dirs.append(job.upload_dir)
                        job.upload_dir = None
                elif job.status == "running":
                    job.cancelled = True
                    job.cancel_event.set()
                    job.stage = "正在取消…"
        for folder in cleanup_dirs:
            cleanup_path_quiet(folder)
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            with self._lock:
                if self._active_job_id is None:
                    break
            time.sleep(0.05)

    def cleanup_work(self) -> dict[str, int]:
        with self._lock:
            active_uploads = {
                job.upload_dir.name
                for job in self._jobs.values()
                if job.status in ("queued", "running") and job.upload_dir is not None
            }
            active_id = self._active_job_id
        removed = 0
        freed = 0
        if self.uploads_dir.is_dir():
            for child in list(self.uploads_dir.iterdir()):
                if child.name in active_uploads:
                    continue
                if child.is_dir() or child.is_file():
                    size = cleanup_path_quiet(child)
                    if not child.exists():
                        removed += 1
                        freed += size
        exclude_jobs: set[str] = set()
        if active_id is not None:
            # Active pipeline job writes its own timestamped directory; keep the
            # newest directory while a job is running to avoid touching live output.
            pruned_r, pruned_f = prune_work_dirs(
                self.work_dir, keep=1, exclude=exclude_jobs
            )
        else:
            pruned_r, pruned_f = prune_work_dirs(
                self.work_dir, keep=0, exclude=exclude_jobs
            )
        return {
            "removedDirs": removed + pruned_r,
            "freedBytes": freed + pruned_f,
        }

    # -- worker -----------------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            job = self.get(job_id)
            if job is None:
                self._queue.task_done()
                continue
            skip = False
            cleanup_dir: Path | None = None
            with self._lock:
                if job.cancelled or self._shutdown_event.is_set():
                    job.cancelled = True
                    job.cancel_event.set()
                    if job.status == "queued":
                        job.status = "cancelled"
                        job.stage = "已取消"
                        job.finished_at = time.time()
                    cleanup_dir = job.upload_dir
                    job.upload_dir = None
                    skip = True
            if skip:
                if cleanup_dir is not None:
                    cleanup_path_quiet(cleanup_dir)
                self._queue.task_done()
                continue
            try:
                self._run(job)
            except Exception as exc:  # last-resort guard, worker must survive
                with self._lock:
                    if job.cancelled:
                        job.status = "cancelled"
                        job.stage = "已取消"
                        job.error = None
                    else:
                        job.status = "failed"
                        job.stage = "失败"
                        job.error = {"code": type(exc).__name__, "message": str(exc)}
                    job.finished_at = time.time()
                    if job.started_at is not None:
                        job.elapsed_sec = job.finished_at - job.started_at
            finally:
                with self._lock:
                    self._active_job_id = None
                self._queue.task_done()

    def _read_log_tail(self, log_path: Path | None) -> list[str]:
        path = log_path or (self.logs_dir / "last_run.log")
        try:
            if path.is_file():
                return tail_lines(read_text(path), LOG_TAIL_LIMIT)
        except OSError:
            pass
        return []

    def _run(self, job: Job) -> None:
        config = load_config()
        upload_to_clean: Path | None
        with self._lock:
            self._active_job_id = job.id
            job.status = "running"
            job.started_at = time.time()
            job.stage = "正在识别乐谱（Audiveris）…" if job.engine == "audiveris" else "正在识别乐谱…"
            upload_to_clean = job.upload_dir
            job.upload_dir = None

        def _on_progress(stage_text: str) -> None:
            with self._lock:
                if not job.cancelled:
                    job.stage = stage_text

        try:
            engine = build_engine(job.engine, config, data_dir=self.root)
            pp_opts = None
            if job.auto_fix or job.default_tempo is not None:
                pp_opts = PostprocessOptions(
                    merge_piano_parts=job.merge_parts,
                    fix_unmatched_ties=True,
                    clean_fingerings=True,
                    default_tempo=job.default_tempo,
                )
            extra_kwargs: dict[str, Any] = {}
            if job.sheets:
                extra_kwargs["sheets"] = job.sheets
            if job.auto_fix or pp_opts is not None:
                extra_kwargs["auto_fix"] = True
                extra_kwargs["postprocess_options"] = pp_opts
            extra_kwargs["save_source_pdf"] = True
            result = self.convert_fn(
                job.input_path,
                engine=engine,
                output=self.output_dir,
                output_format="mxl",
                root=self.root,
                timeout_seconds=config.timeout_seconds,
                cancel_event=job.cancel_event,
                on_progress=_on_progress,
                conflict=job.conflict,
                **extra_kwargs,
            )
        except EngineError as exc:
            tail = self._read_log_tail(exc.log_path)
            with self._lock:
                if exc.code == "ENGINE_CANCELLED" or job.cancelled:
                    job.status = "cancelled"
                    job.stage = "已取消"
                    job.error = {"code": "ENGINE_CANCELLED", "message": exc.message}
                else:
                    job.status = "failed"
                    job.stage = "失败"
                    job.error = {"code": exc.code, "message": exc.message}
                job.log_tail = tail
                job.finished_at = time.time()
                job.elapsed_sec = job.finished_at - (job.started_at or job.finished_at)
            return
        except Exception as exc:
            tail = self._read_log_tail(None)
            with self._lock:
                if job.cancelled:
                    job.status = "cancelled"
                    job.stage = "已取消"
                    job.error = {"code": "ENGINE_CANCELLED", "message": "转换任务已取消"}
                else:
                    job.status = "failed"
                    job.stage = "失败"
                    job.error = {"code": type(exc).__name__, "message": str(exc)}
                job.log_tail = tail
                job.finished_at = time.time()
                job.elapsed_sec = job.finished_at - (job.started_at or job.finished_at)
            return
        finally:
            if upload_to_clean is not None:
                cleanup_path_quiet(upload_to_clean)

        outputs: list[dict[str, str]] = []
        output_file: str | None = None
        for path in result.outputs:
            rel = catalog.relative_output_file(self.output_dir, path)
            outputs.append(
                {
                    "file": rel or Path(path).name,
                    "path": str(path),
                    "downloadUrl": (
                        "/api/artifacts/download?file=" + quote(rel, safe="")
                        if rel
                        else ""
                    ),
                }
            )
            if output_file is None:
                output_file = rel
        tail = self._read_log_tail(result.log_path)
        with self._lock:
            job.status = "succeeded"
            job.stage = "完成"
            job.engine = result.engine
            job.engine_version = result.engine_version
            job.summary = result.summary
            job.warnings = list((result.summary or {}).get("warnings") or [])
            job.outputs = outputs
            job.output_file = output_file
            job.log_tail = tail
            job.finished_at = time.time()
            job.elapsed_sec = job.finished_at - (job.started_at or job.finished_at)


class RenameBody(BaseModel):
    outputFile: str
    displayTitle: str


class AudiverisBody(BaseModel):
    path: str


class DeleteBody(BaseModel):
    outputFile: str
    deleteFile: bool = False


class RevealBody(BaseModel):
    outputFile: str | None = None


class ScoreEditBody(BaseModel):
    outputFile: str
    noteUpdates: list[dict[str, Any]] = []
    deleteNotes: list[str] = []
    addNotes: list[dict[str, Any]] = []
    meta: dict[str, Any] | None = None
    autoFix: bool = False
    mergePianoParts: bool = True
    fixOutOfRange: bool = False


class ScoreFileBody(BaseModel):
    outputFile: str


class ScoreCompareBody(BaseModel):
    outputFile: str
    against: str = "backup"
    otherFile: str | None = None


class AiSettingsBody(BaseModel):
    enabled: bool = False
    provider: str = "gemini"
    baseUrl: str = ""
    model: str = ""
    apiKey: str | None = None
    clearApiKey: bool = False


class ScoreAiAssistBody(BaseModel):
    outputFile: str
    mode: str = "metadata"
    measures: list[int] | None = None


def _reveal_in_explorer(target: Path, select: bool) -> None:
    if os.name != "nt":
        raise HTTPException(
            status_code=400,
            detail={"code": "UNSUPPORTED_OS", "message": "定位功能仅支持 Windows 本机"},
        )
    argument = f"/select,{target}" if select else str(target)
    try:
        subprocess.run(
            ["explorer.exe", argument],
            shell=False,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(
            status_code=500,
            detail={"code": "REVEAL_FAILED", "message": f"无法调用资源管理器: {exc}"},
        ) from exc


def create_app(
    root: Path | str | None = None,
    convert_fn: Callable[..., ConversionResult] | None = None,
) -> FastAPI:
    root_path = Path(root).resolve() if root is not None else paths.data_dir().resolve()
    for sub in ("output", "work", "logs", "config", "sources", "backups"):
        ensure_dir(root_path / sub)
    manager = JobManager(root_path, convert_fn=convert_fn)
    app = FastAPI(title="pdf2score", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = manager
    app.state.root = root_path
    app.state.output_dir = root_path / "output"
    app.mount(
        "/static",
        StaticFiles(directory=str(paths.static_dir())),
        name="static",
    )

    @app.middleware("http")
    async def local_only_guard(request: Request, call_next):
        host_header = request.headers.get("host")
        if host_header and _extract_hostname(host_header) not in _ALLOWED_HOSTS:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": {
                        "code": "FORBIDDEN_HOST",
                        "message": "仅允许本机回环访问",
                    }
                },
            )
        if request.method in _UNSAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None:
                if origin.strip().lower() == "null" or _extract_hostname(origin) not in _ALLOWED_HOSTS:
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": {
                                "code": "FORBIDDEN_ORIGIN",
                                "message": "拒绝跨站请求",
                            }
                        },
                    )
            fetch_site = request.headers.get("sec-fetch-site")
            if fetch_site is not None and fetch_site.strip().lower() not in ("same-origin", "none"):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": {
                            "code": "FORBIDDEN_ORIGIN",
                            "message": "拒绝跨站请求",
                        }
                    },
                )
        return await call_next(request)

    def _settings_payload() -> dict[str, Any]:
        config = load_config()
        resolved, source = resolve_audiveris_executable(config, data_dir=root_path)
        homr_resolved, homr_source = resolve_homr_executable(config, data_dir=root_path)
        settings = load_settings(root_path)
        return {
            "dataDir": str(root_path),
            "outputDir": str(app.state.output_dir),
            "settingsFile": str(root_path / "config" / "settings.json"),
            "desktop": paths.is_frozen(),
            "audiverisPath": str(resolved) if resolved else "",
            "audiverisSource": source,
            "audiverisSaved": str(settings.get("audiveris_path") or ""),
            "homrPath": str(homr_resolved) if homr_resolved else "",
            "homrSource": homr_source,
            "homrSaved": str(settings.get("homr_path") or ""),
            "aiAssist": ai_assist.public_ai_settings(settings),
        }

    def _http_error(exc: Exception) -> HTTPException:
        if isinstance(exc, FileNotFoundError):
            return HTTPException(
                status_code=404,
                detail={"code": "NOT_FOUND", "message": str(exc)},
            )
        if isinstance(exc, CatalogError):
            return HTTPException(
                status_code=400,
                detail={"code": "BAD_PATH", "message": str(exc)},
            )
        return HTTPException(
            status_code=400,
            detail={"code": type(exc).__name__, "message": str(exc)},
        )

    @app.get("/")
    def index() -> FileResponse:
        page = paths.static_dir() / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=500, detail="index.html missing")
        return FileResponse(page, media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    def api_health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/engines")
    def api_engines() -> dict[str, Any]:
        config = load_config()
        return {
            "defaultEngine": config.default_engine,
            "engines": engine_statuses(config, data_dir=root_path),
        }

    @app.get("/api/settings")
    def api_settings() -> dict[str, Any]:
        return _settings_payload()

    @app.post("/api/settings/audiveris")
    def api_set_audiveris(body: AudiverisBody) -> dict[str, Any]:
        raw = (body.path or "").strip().strip('"')
        if not raw:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_AUDIVERIS_PATH", "message": "路径不能为空"},
            )
        candidate = Path(raw).expanduser()
        if candidate.suffix.lower() != ".exe" or not candidate.is_file():
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "INVALID_AUDIVERIS_PATH",
                    "message": "请选择存在的 Audiveris.exe 可执行文件",
                },
            )
        save_settings({"audiveris_path": str(candidate.resolve())}, root_path)
        config = load_config()
        engines = engine_statuses(config, data_dir=root_path, force_probe=True)
        aud_ok = any(
            item["name"] == "audiveris"
            and item.get("installed")
            and item.get("available")
            for item in engines
        )
        return {
            "ok": True,
            "audiverisAvailable": aud_ok,
            "settings": _settings_payload(),
            "engines": engines,
        }

    @app.post("/api/settings/homr")
    def api_set_homr(body: AudiverisBody) -> dict[str, Any]:
        raw = (body.path or "").strip().strip('"')
        if not raw:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_HOMR_PATH", "message": "路径不能为空"},
            )
        candidate = Path(raw).expanduser()
        if candidate.suffix.lower() not in (".exe", ".cmd", ".bat") or not candidate.is_file():
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "INVALID_HOMR_PATH",
                    "message": "请选择存在的 homr.exe 可执行文件",
                },
            )
        save_settings({"homr_path": str(candidate.resolve())}, root_path)
        config = load_config()
        engines = engine_statuses(config, data_dir=root_path, force_probe=True)
        homr_ok = any(
            item["name"] == "homr"
            and item.get("installed")
            and item.get("available")
            for item in engines
        )
        return {
            "ok": True,
            "homrAvailable": homr_ok,
            "settings": _settings_payload(),
            "engines": engines,
        }

    @app.post("/api/settings/reveal-data")
    def api_reveal_data() -> dict[str, Any]:
        ensure_dir(root_path)
        _reveal_in_explorer(root_path, select=False)
        return {"ok": True, "dataDir": str(root_path)}

    @app.post("/api/settings/ai")
    def api_set_ai_settings(body: AiSettingsBody) -> dict[str, Any]:
        current = load_settings(root_path)
        prev_ai = ai_assist.normalize_ai_settings(current.get("ai_assist"))
        next_key = "" if body.clearApiKey else (
            body.apiKey.strip() if body.apiKey is not None else prev_ai["apiKey"]
        )
        next_ai = ai_assist.normalize_ai_settings(
            {
                "enabled": body.enabled,
                "provider": body.provider,
                "baseUrl": body.baseUrl,
                "model": body.model,
                "apiKey": next_key,
            }
        )
        save_settings({"ai_assist": next_ai}, root_path)
        return {"ok": True, "aiAssist": ai_assist.public_ai_settings({"ai_assist": next_ai})}

    @app.get("/api/diagnostics/env")
    def api_diagnostics_env() -> dict[str, Any]:
        return {"ocr": preprocess.check_audiveris_ocr()}

    @app.post("/api/diagnostics/reveal-tessdata")
    def api_reveal_tessdata() -> dict[str, Any]:
        target = preprocess.audiveris_tessdata_dir()
        ensure_dir(target)
        _reveal_in_explorer(target, select=False)
        return {"ok": True, "tessdataDir": str(target)}

    @app.post("/api/convert")
    async def api_convert(
        file: UploadFile = File(...),
        engine: str = Form("audiveris"),
        conflict: str = Form("overwrite"),
        sheets: str = Form(""),
        autoFix: bool = Form(False),
        mergeParts: bool = Form(True),
        defaultTempo: str = Form(""),
    ) -> dict[str, Any]:
        engine_name = (engine or "").strip().lower()
        if engine_name not in ALLOWED_ENGINES:
            raise HTTPException(
                status_code=400,
                detail={"code": "UNKNOWN_ENGINE", "message": f"未知引擎: {engine}"},
            )
        conflict_mode = (conflict or "overwrite").strip().lower()
        if conflict_mode not in ALLOWED_CONFLICTS:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_CONFLICT", "message": f"未知同名策略: {conflict}"},
            )
        try:
            sheet_tokens = preprocess.parse_sheet_selection(sheets)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_SHEETS", "message": str(exc)},
            ) from exc
        parsed_tempo: int | None = None
        if (defaultTempo or "").strip():
            raw_t = defaultTempo.strip()
            if not raw_t.isdigit() or not (20 <= int(raw_t) <= 320):
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_TEMPO", "message": "默认速度需为 20–320 的整数 BPM"},
                )
            parsed_tempo = int(raw_t)
        raw_name = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
        lower_name = raw_name.lower()
        allowed_suffixes = (".pdf", *paths.IMAGE_SUFFIXES) if engine_name == "homr" else (".pdf",)
        suffix = Path(raw_name).suffix.lower()
        if not raw_name or suffix not in allowed_suffixes:
            if engine_name == "homr":
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "INVALID_INPUT",
                        "message": "homr 仅支持 .pdf、.png、.jpg、.jpeg 文件",
                    },
                )
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_PDF", "message": "Audiveris 仅支持 .pdf 文件"},
            )
        safe_name = _ILLEGAL_FILENAME_RE.sub("_", raw_name)
        if not safe_name.lower().endswith(allowed_suffixes):
            safe_name += suffix
        token = new_job_id()
        upload_dir = manager.uploads_dir / token
        ensure_dir(upload_dir)
        target = upload_dir / safe_name
        total = 0
        try:
            with target.open("wb") as handle:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail={
                                "code": "FILE_TOO_LARGE",
                                "message": "文件超过 50 MB 上限",
                            },
                        )
                    handle.write(chunk)
            with target.open("rb") as handle:
                head = handle.read(8)
            if suffix == ".pdf" and head[:5] != b"%PDF-":
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_PDF", "message": "文件头不是 %PDF-，不是有效 PDF"},
                )
            if suffix == ".png" and head != b"\x89PNG\r\n\x1a\n":
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_INPUT", "message": "文件头不是有效 PNG 图片"},
                )
            if suffix in (".jpg", ".jpeg") and head[:3] != b"\xff\xd8\xff":
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_INPUT", "message": "文件头不是有效 JPEG 图片"},
                )
            job = manager.submit(
                target,
                raw_name,
                engine_name,
                upload_dir=upload_dir,
                conflict=conflict_mode,
                sheets=sheet_tokens,
                auto_fix=autoFix,
                merge_parts=mergeParts,
                default_tempo=parsed_tempo,
            )
        except HTTPException:
            cleanup_path_quiet(upload_dir)
            raise
        finally:
            await file.close()

        return {"jobId": job.id, "status": job.status}

    @app.get("/api/jobs")
    def api_jobs(limit: int = 30) -> dict[str, Any]:
        return manager.list_snapshots(limit=min(max(1, limit), MAX_RETAINED_JOBS))

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str) -> dict[str, Any]:
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "任务不存在或已过期"},
            )
        return manager.snapshot(job)

    @app.post("/api/jobs/{job_id}/cancel")
    def api_cancel_job(job_id: str) -> dict[str, Any]:
        snap, already = manager.cancel(job_id)
        if snap is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "任务不存在或已过期"},
            )
        return {"ok": True, "alreadyFinished": already, "job": snap}

    @app.post("/api/maintenance/cleanup-work")
    def api_cleanup_work() -> dict[str, Any]:
        result = manager.cleanup_work()
        return {"ok": True, **result}

    @app.get("/api/history")
    def api_history() -> dict[str, Any]:
        entries = catalog.list_entries(app.state.output_dir)
        for entry in entries:
            entry["downloadUrl"] = (
                "/api/artifacts/download?file="
                + quote(entry["outputFile"], safe="")
                if entry.get("exists")
                else ""
            )
        return {
            "entries": entries,
            "outputDir": str(app.state.output_dir),
            "count": len(entries),
        }

    @app.get("/api/artifacts/download")
    def api_download(file: str) -> FileResponse:
        try:
            target = catalog.resolve_artifact(app.state.output_dir, file)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        return FileResponse(
            target,
            media_type="application/octet-stream",
            filename=target.name,
        )

    @app.get("/api/artifacts/source-pdf")
    def api_source_pdf(file: str) -> FileResponse:
        try:
            rel = catalog.normalize_rel_path(file)
            catalog.resolve_artifact(app.state.output_dir, rel)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        src_media, _kind = paths.find_source_media(root_path, rel)
        if src_media is None or not src_media.is_file():
            raise HTTPException(
                status_code=404,
                detail={"code": "SOURCE_PDF_NOT_FOUND", "message": "未找到对应的原谱文件"},
            )
        suffix = src_media.suffix.lower()
        if suffix == ".png":
            media_type = "image/png"
        elif suffix in (".jpg", ".jpeg"):
            media_type = "image/jpeg"
        else:
            media_type = "application/pdf"
        return FileResponse(
            src_media,
            media_type=media_type,
            headers={"Content-Disposition": "inline"},
        )

    @app.get("/api/score")
    def api_get_score(file: str) -> dict[str, Any]:
        try:
            rel = catalog.normalize_rel_path(file)
            target = catalog.resolve_artifact(app.state.output_dir, rel)
            model = score_editor.load_score_model(target)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "SCORE_PARSE_ERROR", "message": str(exc)},
            ) from exc
        src_media, src_kind = paths.find_source_media(root_path, rel)
        has_source = src_media is not None
        has_backup = paths.backup_mxl_path(root_path, rel).is_file()
        return {
            "ok": True,
            "outputFile": rel,
            "hasSourcePdf": has_source,
            "sourceKind": src_kind,
            "sourcePdfUrl": (
                "/api/artifacts/source-pdf?file=" + quote(rel, safe="")
                if has_source
                else ""
            ),
            "hasBackup": has_backup,
            "model": model,
        }

    @app.post("/api/score/edit")
    def api_edit_score(body: ScoreEditBody) -> dict[str, Any]:
        try:
            return score_editor.apply_score_edits(
                root_path, body.outputFile, body.model_dump()
            )
        except (CatalogError, FileNotFoundError, ValueError) as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "SCORE_EDIT_FAILED", "message": str(exc)},
            ) from exc

    @app.post("/api/score/restore")
    def api_restore_score(body: ScoreFileBody) -> dict[str, Any]:
        try:
            return score_editor.restore_original(root_path, body.outputFile)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/score/compare")
    def api_compare_score(body: ScoreCompareBody) -> dict[str, Any]:
        try:
            rel = catalog.normalize_rel_path(body.outputFile)
            current = catalog.resolve_artifact(app.state.output_dir, rel)
            if body.against == "backup":
                other = paths.backup_mxl_path(root_path, rel)
                if not other.is_file():
                    raise FileNotFoundError("尚无编辑前原版备份可供对比")
                label = "编辑前原版"
            else:
                if not body.otherFile:
                    raise CatalogError("请选择要比对的另一份产物")
                other_rel = catalog.normalize_rel_path(body.otherFile)
                other = catalog.resolve_artifact(app.state.output_dir, other_rel)
                label = other_rel
            diff = score_editor.compare_scores(current, other)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        return {"ok": True, "label": label, **diff}

    @app.post("/api/score/ai-assist")
    def api_score_ai_assist(body: ScoreAiAssistBody) -> dict[str, Any]:
        try:
            rel = catalog.normalize_rel_path(body.outputFile)
            target = catalog.resolve_artifact(app.state.output_dir, rel)
            model = score_editor.load_score_model(target)
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        src_pdf = paths.source_pdf_path(root_path, rel)
        settings = load_settings(root_path)
        try:
            result = ai_assist.run_ai_assist(
                body.mode,
                model,
                pdf_path=src_pdf if src_pdf.is_file() else None,
                ai_config=settings.get("ai_assist"),
                measures=body.measures,
            )
        except ai_assist.AiAssistError as exc:
            status = 400 if exc.code in ("AI_NOT_CONFIGURED", "INVALID_AI_MODE") else 502
            raise HTTPException(
                status_code=status,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        return {"ok": True, **result}

    @app.post("/api/history/rename")
    def api_rename(body: RenameBody) -> dict[str, Any]:
        try:
            entry = catalog.update_display_title(
                app.state.output_dir, body.outputFile, body.displayTitle
            )
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        entry["downloadUrl"] = (
            "/api/artifacts/download?file=" + quote(entry["outputFile"], safe="")
            if entry.get("exists")
            else ""
        )
        return {"ok": True, "entry": entry}

    @app.post("/api/history/delete")
    def api_delete(body: DeleteBody) -> dict[str, Any]:
        try:
            result = catalog.delete_entry(
                app.state.output_dir, body.outputFile, delete_file=body.deleteFile
            )
        except (CatalogError, FileNotFoundError) as exc:
            raise _http_error(exc) from exc
        return {"ok": True, **result}

    @app.post("/api/history/reveal")
    def api_reveal(body: RevealBody) -> dict[str, Any]:
        output_dir = app.state.output_dir.resolve()
        if body.outputFile:
            try:
                target = catalog.resolve_artifact(output_dir, body.outputFile)
            except (CatalogError, FileNotFoundError) as exc:
                raise _http_error(exc) from exc
            _reveal_in_explorer(target, select=True)
        else:
            ensure_dir(output_dir)
            _reveal_in_explorer(output_dir, select=False)
        return {"ok": True}

    return app


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def run_ui(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
) -> int:
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"[pdf2score] refusing non-loopback host: {host} (use 127.0.0.1)")
        return 2
    if _port_in_use(host, port):
        print(
            f"[pdf2score] port {port} is already in use; "
            f"try: .venv\\Scripts\\python.exe -m pdf2score.web --port {port + 1}"
        )
        return 1
    import uvicorn

    url = f"http://{host}:{port}/"
    print(f"[pdf2score] UI: {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host=host, port=port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="pdf2score.web")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    return run_ui(host=args.host, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
