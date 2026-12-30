"""End-to-end conversion pipeline: stage -> OMR -> package -> verify -> copy."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import catalog, paths
from .engines.base import EngineError, OmrEngine
from .models import ConversionResult, EngineOptions
from .mxl import (
    normalize_musicxml_bytes,
    pack_mxl,
    read_musicxml_bytes,
    write_musicxml,
)
from .paths import (
    copy_to_target,
    ensure_dir,
    natural_stem,
    new_job_id,
    read_text,
    stage_input_pdf,
    write_text_atomic,
)
from .verify import verify_file

REPO_ROOT = paths.REPO_ROOT
OUTPUT_FORMATS = ("mxl", "musicxml", "both")
MAIN_XML_NAME = "score.musicxml"


def _resolve_output_paths(
    output: str | Path | None,
    input_stem: str,
    output_format: str,
    default_dir: Path,
) -> tuple[Path, Path]:
    raw = Path(output) if output not in (None, "") else default_dir
    raw = raw.expanduser()
    is_file_target = (
        raw.suffix.lower() in (".mxl", ".musicxml", ".xml")
        and not (raw.exists() and raw.is_dir())
    )
    if is_file_target:
        parent = raw.parent
        stem = raw.stem or natural_stem(input_stem)
    else:
        parent = raw
        stem = natural_stem(input_stem)
    return parent / f"{stem}.mxl", parent / f"{stem}.musicxml"


def _write_run_log(
    log_path: Path,
    header: str,
    engine_text: str,
    footer_lines: list[str],
) -> None:
    sections = [header.rstrip(), "", "--- engine log ---", engine_text.rstrip("\n")]
    if footer_lines:
        sections.extend(["", "--- pipeline ---", *footer_lines])
    write_text_atomic(log_path, "\n".join(sections).rstrip() + "\n")


def convert_pdf(
    pdf_path: str | Path,
    *,
    engine: OmrEngine,
    output: str | Path | None = None,
    output_format: str = "mxl",
    root: str | Path | None = None,
    timeout_seconds: int = 600,
) -> ConversionResult:
    """Run one conversion job and return output paths plus QC summary."""
    if output_format not in OUTPUT_FORMATS:
        raise ValueError(f"unsupported output format: {output_format}")

    root_path = (
        Path(root).resolve() if root is not None else paths.data_dir().resolve()
    )
    input_path = Path(pdf_path).expanduser()
    log_path = root_path / "logs" / "last_run.log"
    job_id = new_job_id()
    work_dir = root_path / "work" / job_id
    ensure_dir(work_dir)
    header = (
        f"== pdf2score job {job_id} ==\n"
        f"engine={engine.name}\n"
        f"input={input_path}\n"
        f"output_format={output_format}"
    )

    try:
        staged = stage_input_pdf(input_path, work_dir)
    except Exception as exc:
        write_text_atomic(
            log_path,
            header
            + "\n\n--- pipeline ---\nstatus=ERROR_INPUT\n"
            + f"{type(exc).__name__}: {exc}\n",
        )
        raise

    try:
        engine_result = engine.convert(
            staged,
            work_dir,
            EngineOptions(timeout_seconds=timeout_seconds),
        )
    except EngineError as exc:
        engine_text = (
            read_text(exc.log_path)
            if exc.log_path and Path(exc.log_path).is_file()
            else f"{exc.code}: {exc.message}\n"
        )
        _write_run_log(
            log_path,
            header + "\nengine_version=unknown",
            engine_text,
            ["status=ERROR", f"{exc.code}: {exc.message}"],
        )
        raise
    except Exception as exc:
        _write_run_log(
            log_path,
            header + "\nengine_version=unknown",
            "",
            ["status=ERROR", f"{type(exc).__name__}: {exc}"],
        )
        raise

    engine_log_text = (
        read_text(engine_result.log_path)
        if engine_result.log_path and Path(engine_result.log_path).is_file()
        else ""
    )
    try:
        raw_bytes = read_musicxml_bytes(engine_result.raw_xml)
        normalized = normalize_musicxml_bytes(raw_bytes)
        final_dir = work_dir / "final"
        ensure_dir(final_dir)
        job_mxl = final_dir / "score.mxl"
        job_xml = final_dir / MAIN_XML_NAME

        if output_format in ("mxl", "both"):
            pack_mxl(normalized, job_mxl, main_name=MAIN_XML_NAME)
        if output_format in ("musicxml", "both"):
            write_musicxml(normalized, job_xml)

        mxl_target, xml_target = _resolve_output_paths(
            output, input_path.stem, output_format, root_path / "output"
        )
        outputs: list[Path] = []
        verify_target: Path | None = None
        if output_format in ("mxl", "both"):
            outputs.append(copy_to_target(job_mxl, mxl_target))
            verify_target = outputs[-1]
        if output_format in ("musicxml", "both"):
            outputs.append(copy_to_target(job_xml, xml_target))
            if verify_target is None:
                verify_target = outputs[-1]
        if verify_target is None:
            raise RuntimeError("no output was produced")
        summary: dict[str, Any] = verify_file(verify_target)
    except Exception as exc:
        _write_run_log(
            log_path,
            header + f"\nengine_version={engine_result.version or 'unknown'}",
            engine_log_text,
            ["status=ERROR", f"{type(exc).__name__}: {exc}"],
        )
        raise

    catalog_note = "catalog=skipped"
    if outputs:
        artifact = next(
            (path for path in outputs if path.suffix.lower() == ".mxl"), outputs[0]
        )
        try:
            record = catalog.register_conversion(
                root_path / "output",
                artifact,
                original_name=input_path.name,
                display_title=input_path.stem,
                engine=engine_result.engine,
                engine_version=engine_result.version,
                elapsed_seconds=engine_result.duration_seconds,
                summary=summary,
            )
            catalog_note = "catalog=OK:" + record["outputFile"]
        except Exception as exc:  # catalog must never break a finished conversion
            catalog_note = f"catalog=ERROR:{type(exc).__name__}: {exc}"

    footer = [
        "status=OK",
        f"engine={engine_result.engine}",
        f"engine_version={engine_result.version or 'unknown'}",
        f"duration_seconds={engine_result.duration_seconds:.2f}",
        "outputs=" + "; ".join(str(path) for path in outputs),
        catalog_note,
        "verify=" + json.dumps(summary, ensure_ascii=False),
    ]
    _write_run_log(
        log_path,
        header + f"\nengine_version={engine_result.version or 'unknown'}",
        engine_log_text,
        footer,
    )
    return ConversionResult(
        job_id=job_id,
        engine=engine_result.engine,
        engine_version=engine_result.version,
        outputs=outputs,
        verify_file=verify_target,
        summary=summary,
        log_path=log_path,
        work_dir=work_dir,
    )
