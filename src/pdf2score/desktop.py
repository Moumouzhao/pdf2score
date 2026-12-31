"""No-console Windows desktop entry: local uvicorn server + pywebview window.

The web layer still talks to the same FastAPI app; this module only starts the
server on a free loopback port, waits for readiness, then opens a native
WebView2 window. No OMR engine is bundled: Audiveris.exe is called externally.
"""

from __future__ import annotations

import ctypes
import hashlib
import multiprocessing
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
from datetime import datetime
from pathlib import Path

from pdf2score import paths


MAX_DESKTOP_LOG_BYTES = 2 * 1024 * 1024


def _rotate_log_if_needed(path: Path, max_bytes: int = MAX_DESKTOP_LOG_BYTES) -> None:
    """Rotate a log file to ``<name>.1`` once it reaches ``max_bytes``."""
    if max_bytes <= 0:
        return
    try:
        if path.is_file() and path.stat().st_size >= max_bytes:
            backup = path.with_name(path.name + ".1")
            os.replace(path, backup)
    except OSError:
        pass


class _LogFileStream:
    """Minimal text stream writing to logs/desktop.log (safe without console)."""

    encoding = "utf-8"

    def __init__(self, path: Path, max_bytes: int = MAX_DESKTOP_LOG_BYTES) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = Path(path)
        self._max_bytes = max_bytes
        _rotate_log_if_needed(self._path, self._max_bytes)
        self._fh = open(self._path, "a", encoding="utf-8", errors="replace", buffering=1)
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        if not text:
            return 0
        with self._lock:
            try:
                self._fh.write(text)
                self._fh.flush()
                if self._max_bytes > 0 and self._fh.tell() >= self._max_bytes:
                    try:
                        self._fh.close()
                    except Exception:
                        pass
                    _rotate_log_if_needed(self._path, self._max_bytes)
                    self._fh = open(
                        self._path,
                        "a",
                        encoding="utf-8",
                        errors="replace",
                        buffering=1,
                    )
            except Exception:
                pass
        return len(text)

    def flush(self) -> None:
        with self._lock:
            try:
                self._fh.flush()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.close()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return self._fh.fileno()


def _append_log(message: str) -> None:
    try:
        path = paths.desktop_log()
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_needed(path)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8", errors="replace") as handle:
            handle.write(f"{stamp} {message}\n")
    except Exception:
        pass


def _setup_log_streams() -> None:
    """Redirect stdout/stderr in windowed builds so uvicorn/logging never hits None."""
    if not paths.is_frozen() and sys.stdout is not None and sys.stderr is not None:
        return
    need_stdout = sys.stdout is None or not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty()
    need_stderr = sys.stderr is None or not hasattr(sys.stderr, "isatty") or not sys.stderr.isatty()
    if need_stdout or need_stderr:
        stream = _LogFileStream(paths.desktop_log())
        if need_stdout:
            sys.stdout = stream
        if need_stderr:
            sys.stderr = stream


def _message_box(text: str, title: str = "拾谱 · ScoreLoom") -> None:
    try:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(0, str(text), str(title), 0x10)
    except Exception:
        pass


def find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _wait_ready(port: int, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/api/health"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance(data_dir: Path) -> tuple[int | None, bool]:
    """Acquire a per-data-dir Windows named mutex.

    Returns ``(handle, already_running)``.
    """
    if os.name != "nt":
        return None, False
    digest = hashlib.sha1(
        str(Path(data_dir).resolve()).lower().encode("utf-8")
    ).hexdigest()[:12]
    name = f"Local\\pdf2score_desktop_{digest}"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None, False
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None, True
    return int(handle), False


def _release_single_instance(handle: int | None) -> None:
    if not handle or os.name != "nt":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def _webview2_runtime_present() -> bool:
    """Best-effort check for the Microsoft Edge WebView2 Runtime on Windows."""
    roots = []
    for env_name, default in (
        ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ("ProgramFiles", r"C:\Program Files"),
    ):
        base = os.environ.get(env_name) or default
        roots.append(Path(base) / "Microsoft" / "EdgeWebView" / "Application")
    for root in roots:
        try:
            if root.is_dir() and any(root.iterdir()):
                return True
        except OSError:
            pass
    try:
        import winreg

        key_path = (
            r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"
            r"\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        )
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    if pv and pv != "0.0.0.0":
                        return True
            except OSError:
                continue
    except Exception:
        pass
    return False


class DesktopApi:
    """JS API exposed to the page as window.pywebview.api (native dialogs).

    Keep the window reference private (underscore-prefixed): pywebview walks
    every public attribute of js_api objects recursively, which would otherwise
    introspect the whole WebView2 COM tree from the wrong thread.
    """

    def __init__(self) -> None:
        self._window = None

    def bind_window(self, window) -> None:
        self._window = window

    def choose_audiveris(self) -> str:
        if self._window is None:
            return ""
        try:
            import webview

            result = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                directory=str(Path(r"C:\Program Files\Audiveris")),
                file_types=("Executable (*.exe)", "All files (*.*)"),
            )
        except Exception:
            _append_log("choose_audiveris dialog failed: " + traceback.format_exc())
            return ""
        if not result:
            return ""
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else ""
        return str(result)

    def choose_homr(self) -> str:
        if self._window is None:
            return ""
        try:
            import webview

            start_dir = Path.home() / ".local" / "bin"
            if not start_dir.is_dir():
                start_dir = Path.home()
            result = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                directory=str(start_dir),
                file_types=("Executable (*.exe;*.cmd;*.bat)", "All files (*.*)"),
            )
        except Exception:
            _append_log("choose_homr dialog failed: " + traceback.format_exc())
            return ""
        if not result:
            return ""
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else ""
        return str(result)


def _looks_like_webview2_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    markers = ("webview2", "edgechromium", "clr", "webview runtime")
    return any(marker in text for marker in markers)


def main() -> int:
    multiprocessing.freeze_support()
    try:
        paths.ensure_data_dirs()
    except Exception:
        pass
    _setup_log_streams()
    _append_log(
        f"desktop start frozen={paths.is_frozen()} data={paths.data_dir()} "
        f"resources={paths.resource_dir()}"
    )
    server = None
    manager = None
    thread: threading.Thread | None = None
    mutex_handle: int | None = None
    shutting_down = threading.Event()

    def shutdown_all() -> None:
        if shutting_down.is_set():
            return
        shutting_down.set()
        if manager is not None:
            try:
                manager.shutdown(timeout=4.0)
            except Exception:
                pass
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
    try:
        if os.name != "nt":
            raise RuntimeError("desktop build targets Windows only")
        mutex_handle, already_running = _acquire_single_instance(paths.data_dir())
        if already_running:
            _append_log("another desktop instance is already running; exiting")
            _message_box("拾谱 · ScoreLoom 已经在运行中，请切换到已打开的窗口。")
            return 0
        if not _webview2_runtime_present():
            _append_log("WebView2 runtime not detected")
            _message_box(
                "未检测到 Microsoft Edge WebView2 运行时。\n"
                "请前往微软官网安装 WebView2 Runtime 后重试：\n"
                "https://developer.microsoft.com/microsoft-edge/webview2/"
            )
            return 1

        import uvicorn
        import webview
        from pdf2score.web import create_app

        # pywebview 6.2.1: downloads are disabled by default; enable them so the
        # page's "下载 .mxl" links work inside WebView2.
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

        port = find_free_port()
        app = create_app()
        manager = app.state.manager
        # log_config=None + access_log=False: default uvicorn formatters call
        # isatty() on stdout/stderr, which are None in a --noconsole build.
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            access_log=False,
            log_level="critical",
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run, name="pdf2score-uvicorn", daemon=True
        )
        thread.start()
        if not _wait_ready(port, timeout=25.0):
            raise RuntimeError("本地服务未能在 25 秒内就绪")
        url = f"http://127.0.0.1:{port}/"
        _append_log(f"desktop server ready url={url}")

        api = DesktopApi()
        window = webview.create_window(
            "拾谱 · ScoreLoom",
            url,
            width=1180,
            height=800,
            min_size=(840, 600),
            background_color="#F6F1E7",
            js_api=api,
            text_select=True,
        )
        api.bind_window(window)

        def on_closed() -> None:
            _append_log("window closed")
            shutdown_all()

        window.events.closed += on_closed
        try:
            webview.start(gui="edgechromium")
        except Exception as exc:
            _append_log("webview start failed: " + traceback.format_exc())
            if _looks_like_webview2_error(exc):
                _message_box(
                    "无法启动内嵌浏览器（WebView2）。\n"
                    "请安装或修复 Microsoft Edge WebView2 运行时：\n"
                    "https://developer.microsoft.com/microsoft-edge/webview2/\n\n"
                    f"日志：{paths.desktop_log()}"
                )
            else:
                _message_box(
                    f"{exc}\n\n请查看日志：{paths.desktop_log()}"
                )
            return 1
        return 0
    except Exception as exc:
        _append_log("fatal: " + traceback.format_exc())
        _message_box(f"拾谱 · ScoreLoom 启动失败：{exc}\n\n请查看日志：{paths.desktop_log()}")
        return 1
    finally:
        shutdown_all()
        _release_single_instance(mutex_handle)
        _append_log("desktop exit")


if __name__ == "__main__":
    raise SystemExit(main())
