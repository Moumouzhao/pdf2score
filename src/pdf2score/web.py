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
from pydantic import BaseModel

from . import catalog, paths, pipeline
from .catalog import CatalogError
from .config import (
    LOG_TAIL_LIMIT,
    load_config,
    load_settings,
    resolve_audiveris_executable,
    save_settings,
)
from .engines.audiveris import AudiverisEngine
from .engines.base import EngineError, OmrEngine
from .engines.homr import HomrEngine
from .models import ConversionResult
from .paths import ensure_dir, new_job_id, read_text, tail_lines

REPO_ROOT = pipeline.REPO_ROOT
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
LOG_TAIL_LIMIT = min(LOG_TAIL_LIMIT, 40)
ALLOWED_ENGINES = ("audiveris", "homr")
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


def _build_engine(name: str, config: Any, data_dir: Path | None = None) -> OmrEngine:
    if name == "audiveris":
        resolved, _ = resolve_audiveris_executable(config, data_dir=data_dir)
        executable = resolved or config.audiveris_executable
        return AudiverisEngine(executable, config.audiveris_args)
    if name == "homr":
        return HomrEngine()
    raise ValueError(f"unknown engine: {name}")


def engine_statuses(
    config: Any | None = None,
    data_dir: Path | None = None,
    *,
    force_probe: bool = False,
) -> list[dict[str, Any]]:
    config = config or load_config()
    statuses: list[dict[str, Any]] = []
    for name in ("audiveris", "homr"):
        if name == "audiveris":
            resolved, source = resolve_audiveris_executable(config, data_dir=data_dir)
            executable = resolved or config.audiveris_executable
            status = (
                AudiverisEngine(executable, config.audiveris_args)
                .probe(force=force_probe)
                .to_dict()
            )
            status["resolvedPath"] = str(resolved) if resolved else None
            status["source"] = source
            if resolved is None:
                status["message"] = "Audiveris executable not detected"
        else:
            status = _build_engine(name, config, data_dir=data_dir).probe().to_dict()
        statuses.append(status)
    return statuses


@dataclass
class Job:
    id: str
    engine: str
    original_name: str
    input_path: Path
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
        self.uploads_dir = self.root / "work" / "web_uploads"
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._queue: queue.Queue[str] = queue.Queue(maxsize=16)
        self._worker = threading.Thread(
            target=self._worker_loop, name="pdf2score-worker", daemon=True
        )
        self._worker.start()

    # -- public API -------------------------------------------------------
    def submit(self, input_path: Path, original_name: str, engine: str) -> Job:
        job_id = new_job_id()
        job = Job(
            id=job_id,
            engine=engine,
            original_name=original_name,
            input_path=Path(input_path),
        )
        with self._lock:
            self._jobs[job_id] = job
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
            status = job.status
            started = job.started_at
            finished = job.finished_at
            if finished is not None and started is not None:
                elapsed = job.elapsed_sec
            elif started is not None:
                elapsed = time.time() - started
            else:
                elapsed = 0.0
            data = {
                "jobId": job.id,
                "engine": job.engine,
                "engineVersion": job.engine_version,
                "originalName": job.original_name,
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
        return data

    # -- worker -----------------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            job = self.get(job_id)
            if job is None:
                self._queue.task_done()
                continue
            try:
                self._run(job)
            except Exception as exc:  # last-resort guard, worker must survive
                with self._lock:
                    job.status = "failed"
                    job.stage = "失败"
                    job.error = {"code": type(exc).__name__, "message": str(exc)}
                    job.finished_at = time.time()
                    if job.started_at is not None:
                        job.elapsed_sec = job.finished_at - job.started_at
            finally:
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
        with self._lock:
            job.status = "running"
            job.started_at = time.time()
            job.stage = "正在识别乐谱（Audiveris）…" if job.engine == "audiveris" else "正在识别乐谱…"
        try:
            engine = _build_engine(job.engine, config, data_dir=self.root)
            result = self.convert_fn(
                job.input_path,
                engine=engine,
                output=self.output_dir,
                output_format="mxl",
                root=self.root,
                timeout_seconds=config.timeout_seconds,
            )
        except EngineError as exc:
            tail = self._read_log_tail(exc.log_path)
            with self._lock:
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
                job.status = "failed"
                job.stage = "失败"
                job.error = {"code": type(exc).__name__, "message": str(exc)}
                job.log_tail = tail
                job.finished_at = time.time()
                job.elapsed_sec = job.finished_at - (job.started_at or job.finished_at)
            return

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
    for sub in ("output", "work", "logs", "config"):
        ensure_dir(root_path / sub)
    manager = JobManager(root_path, convert_fn=convert_fn)
    app = FastAPI(title="pdf2score", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = manager
    app.state.root = root_path
    app.state.output_dir = root_path / "output"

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
        settings = load_settings(root_path)
        return {
            "dataDir": str(root_path),
            "outputDir": str(app.state.output_dir),
            "settingsFile": str(root_path / "config" / "settings.json"),
            "desktop": paths.is_frozen(),
            "audiverisPath": str(resolved) if resolved else "",
            "audiverisSource": source,
            "audiverisSaved": str(settings.get("audiveris_path") or ""),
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

    @app.post("/api/settings/reveal-data")
    def api_reveal_data() -> dict[str, Any]:
        ensure_dir(root_path)
        _reveal_in_explorer(root_path, select=False)
        return {"ok": True, "dataDir": str(root_path)}

    @app.post("/api/convert")
    async def api_convert(
        file: UploadFile = File(...),
        engine: str = Form("audiveris"),
    ) -> dict[str, Any]:
        engine_name = (engine or "").strip().lower()
        if engine_name not in ALLOWED_ENGINES:
            raise HTTPException(
                status_code=400,
                detail={"code": "UNKNOWN_ENGINE", "message": f"未知引擎: {engine}"},
            )
        raw_name = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
        if not raw_name or not raw_name.lower().endswith(".pdf"):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_PDF", "message": "仅支持 .pdf 文件"},
            )
        safe_name = _ILLEGAL_FILENAME_RE.sub("_", raw_name)
        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"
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
                head = handle.read(5)
            if head != b"%PDF-":
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_PDF", "message": "文件头不是 %PDF-，不是有效 PDF"},
                )
        except HTTPException:
            target.unlink(missing_ok=True)
            try:
                upload_dir.rmdir()
            except OSError:
                pass
            raise
        finally:
            await file.close()

        job = manager.submit(target, raw_name, engine_name)
        return {"jobId": job.id, "status": job.status}

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str) -> dict[str, Any]:
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "任务不存在或已过期"},
            )
        return manager.snapshot(job)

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
