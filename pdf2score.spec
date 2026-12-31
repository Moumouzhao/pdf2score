# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir (no console) spec for pdf2score desktop UI.

Audiveris.exe / JRE are intentionally NOT bundled; the app calls an external
Audiveris installation located at runtime. Read-only resources are placed under
_internal so pdf2score.paths.resource_dir() (sys._MEIPASS) finds them:
  _internal/pdf2score/static/index.html
  _internal/config/engines.toml
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "src" / "pdf2score" / "static"), "pdf2score/static"),
    (str(ROOT / "config" / "engines.toml"), "config"),
]

hiddenimports = [
    "pdf2score.web",
    "pdf2score.catalog",
    "pdf2score.desktop",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "fastapi",
    "starlette",
    "multipart",
    "python_multipart",
    "clr_loader",
    "pythonnet",
]

a = Analysis(
    [str(ROOT / "run_desktop.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "IPython",
        "fitz",
        "pymupdf",
        "pymupdf4llm",
        "pymupdf_layout",
        "homr",
        "cv2",
        "onnxruntime",
        "numpy",
        "networkx",
        "httpx",
        "httpcore",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pdf2score",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="pdf2score",
)
