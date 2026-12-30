"""PDF pre-flight inspection, sheet selection parsing, and Audiveris OCR check.

Pure Python standard library implementation (no PyMuPDF/AGPL dependency).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping

_SHEET_TOKEN_RE = re.compile(r"^(\d+)(?:-(\d+))?$")
_PDF_VERSION_RE = re.compile(rb"^%PDF-(\d+\.\d+)")
_PAGE_OBJ_RE = re.compile(rb"/Type\s*/Page(?![A-Za-z])")
_ENCRYPT_RE = re.compile(rb"/Encrypt\b")


def parse_sheet_selection(spec: str | None) -> tuple[str, ...]:
    """Parse Audiveris ``-sheets`` selection such as ``"1, 3-5"``.

    Returns normalized tokens (``("1", "3-5")``) or ``()`` when blank.
    """
    text = (spec or "").strip()
    if not text:
        return ()
    raw_tokens = [tok for tok in re.split(r"[\s,;，；]+", text) if tok]
    if not raw_tokens:
        return ()
    result: list[str] = []
    for tok in raw_tokens:
        match = _SHEET_TOKEN_RE.fullmatch(tok)
        if not match:
            raise ValueError(
                f"invalid sheet selection token: {tok!r} (use e.g. '1-3' or '1, 4-5')"
            )
        start = int(match.group(1))
        end_str = match.group(2)
        if start < 1 or start > 9999:
            raise ValueError(f"sheet number out of range (1..9999): {start}")
        if end_str is not None:
            end = int(end_str)
            if end < start or end > 9999:
                raise ValueError(f"invalid sheet range: {tok!r}")
            result.append(f"{start}-{end}" if end != start else str(start))
        else:
            result.append(str(start))
    return tuple(result)


def inspect_pdf(path: Path | str) -> dict[str, Any]:
    """Perform lightweight pre-flight inspection on a PDF file."""
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError(f"PDF not found: {src}")
    size = src.stat().st_size
    data = src.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise ValueError(f"file does not start with %PDF-: {src.name}")
    ver_match = _PDF_VERSION_RE.match(data[:32])
    version = ver_match.group(1).decode("ascii") if ver_match else None
    encrypted = bool(_ENCRYPT_RE.search(data))
    page_count = len(_PAGE_OBJ_RE.findall(data))
    estimated_pages = page_count if page_count > 0 else None
    warnings: list[str] = []
    if encrypted:
        warnings.append("检测到 PDF 可能包含加密标记；若识别失败请先解除密码/打印限制。")
    if estimated_pages is not None and estimated_pages > 12:
        warnings.append(
            f"估算页数约 {estimated_pages} 页，建议使用“指定页码”分批识别以提升速度与稳定性。"
        )
    return {
        "sizeBytes": size,
        "pdfVersion": version,
        "encrypted": encrypted,
        "estimatedPages": estimated_pages,
        "warnings": warnings,
    }


def audiveris_tessdata_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the default Audiveris Tesseract tessdata directory on Windows."""
    env_map = env if env is not None else os.environ
    appdata = env_map.get("APPDATA")
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "AudiverisLtd" / "audiveris" / "config" / "tessdata"


def check_audiveris_ocr(
    env: Mapping[str, str] | None = None,
    *,
    tessdata_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Check whether Audiveris has Tesseract language packs installed."""
    target_dir = Path(tessdata_dir) if tessdata_dir is not None else audiveris_tessdata_dir(env)
    dir_exists = target_dir.is_dir()
    languages: list[str] = []
    if dir_exists:
        try:
            languages = sorted(
                item.stem
                for item in target_dir.glob("*.traineddata")
                if item.is_file() and item.stat().st_size > 0
            )
        except OSError:
            languages = []
    has_english = "eng" in languages
    if has_english:
        status = "ok"
        message = f"已检测到 OCR 语言包：{', '.join(languages)}"
    else:
        status = "missing_eng"
        message = (
            "未检测到 eng.traineddata：Audiveris 会跳过 TEXTS 步骤，"
            "速度（tempo）、标题和部分指法可能缺失。可将 eng.traineddata 放入上述 tessdata 目录后重试。"
        )
    return {
        "tessdataDir": str(target_dir),
        "dirExists": dir_exists,
        "languages": languages,
        "hasEnglish": has_english,
        "status": status,
        "message": message,
    }
