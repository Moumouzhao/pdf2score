# Third-Party Notices

This document summarizes the external tools and runtime libraries used by `pdf2score`.
All trademarks and copyrights belong to their respective owners.

## External Tools (NOT Bundled)

- **Audiveris** (5.11.0, AGPL-3.0): Invoked strictly as an external, user-installed
  subprocess (`Audiveris.exe`). Its binaries, source code, and bundled JRE are **not**
  included in the `pdf2score` repository or desktop distribution package.
  Upstream: https://github.com/Audiveris/audiveris
- **homr** (1.0.0, AGPL-3.0): Optional engine for scanned/photo PDF and PNG/JPG/JPEG
  sheet music. Invoked strictly as an external, user-installed subprocess (`homr.exe`,
  e.g. via `uv tool install "homr[cpu]"` or an isolated `.venv-homr`). Its code,
  `onnxruntime`, `opencv`, and ONNX model checkpoints are **not** included in the
  `pdf2score` repository or desktop distribution package.
  Upstream: https://github.com/liebharc/homr

## Removed Dependencies

- **PyMuPDF / fitz** (AGPL-3.0): Previously listed in `pyproject.toml` and `pdf2score.spec`
  but unused in code. Removed from both dependencies and the PyInstaller bundle.

## Bundled Python Runtime Dependencies

The Windows directory build (`dist/pdf2score/`) bundles the following open-source
packages installed in the build environment:

| Package | Typical License | Role |
|---|---|---|
| Python 3.12 | PSF License | Runtime interpreter |
| FastAPI | MIT | Local HTTP API framework |
| Starlette | BSD-3-Clause | ASGI toolkit & static file serving |
| Uvicorn | BSD-3-Clause | Embedded loopback ASGI server |
| Pydantic / pydantic-core | MIT | Request model validation |
| python-multipart | Apache-2.0 | Multipart PDF upload parsing |
| AnyIO / h11 / idna / sniffio | MIT / BSD-3-Clause | Async & HTTP transport |
| pywebview | BSD-3-Clause | Native WebView2 window wrapper |
| bottle / proxy_tools | MIT / MIT | pywebview internal dependencies |
| pythonnet / clr_loader / cffi / pycparser | MIT / BSD | .NET / WebView2 bridge |
| PyYAML | MIT | Runtime dependency collected via transitive hooks |
| PyInstaller bootloader | GPL-2.0 with bootloader exception | Freezing toolchain |

For exact license texts, inspect the `*.dist-info` metadata installed inside the
build virtual environment.
