"""pdf2score command line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import paths
from .config import (
    LOG_TAIL_LIMIT,
    AppConfig,
    load_config,
    resolve_audiveris_executable,
)
from .engines.audiveris import AudiverisEngine
from .engines.base import EngineError, OmrEngine
from .engines.homr import HomrEngine
from .paths import read_text, tail_lines
from .pipeline import convert_pdf
from .verify import VerifyError, verify_file


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _build_engine(name: str, config: AppConfig) -> OmrEngine:
    if name == "audiveris":
        resolved, _ = resolve_audiveris_executable(config, data_dir=paths.data_dir())
        executable = resolved or config.audiveris_executable
        return AudiverisEngine(executable, config.audiveris_args)
    if name == "homr":
        return HomrEngine()
    raise ValueError(f"unknown engine: {name}")


def _print_log_tail(log_path: Path, limit: int) -> None:
    if not log_path.is_file():
        return
    lines = tail_lines(read_text(log_path), min(limit, LOG_TAIL_LIMIT))
    if not lines:
        return
    print(
        f"--- last_run.log tail ({len(lines)} lines, max {LOG_TAIL_LIMIT}) ---",
        file=sys.stderr,
    )
    for line in lines:
        print(line, file=sys.stderr)


def _cmd_convert(args: argparse.Namespace) -> int:
    config = load_config()
    engine_name = args.engine or config.default_engine
    log_path = paths.last_run_log()
    try:
        if args.timeout is not None and args.timeout <= 0:
            raise ValueError("--timeout must be a positive integer")
        engine = _build_engine(engine_name, config)
        result = convert_pdf(
            args.pdf,
            engine=engine,
            output=args.out,
            output_format=args.format,
            root=None,
            timeout_seconds=args.timeout or config.timeout_seconds,
        )
    except EngineError as exc:
        _print_log_tail(log_path, config.log_tail_lines)
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {"code": exc.code, "message": exc.message},
                    "log": str(log_path),
                },
                ensure_ascii=True,
                indent=2,
            )
        )
        return 3
    except Exception as exc:
        _print_log_tail(log_path, config.log_tail_lines)
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {"code": type(exc).__name__, "message": str(exc)},
                    "log": str(log_path),
                },
                ensure_ascii=True,
                indent=2,
            )
        )
        return 1

    _print_log_tail(result.log_path, config.log_tail_lines)
    print(
        json.dumps(
            {
                "ok": True,
                "jobId": result.job_id,
                "engine": result.engine,
                "engineVersion": result.engine_version,
                "outputs": [str(path) for path in result.outputs],
                "log": str(result.log_path),
                "verify": result.summary,
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        summary = verify_file(args.file)
    except VerifyError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        return 1
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    return 0


def _cmd_engines(args: argparse.Namespace) -> int:
    config = load_config()
    statuses = [
        _build_engine("audiveris", config).probe().to_dict(),
        _build_engine("homr", config).probe().to_dict(),
    ]
    print(json.dumps({"engines": statuses}, ensure_ascii=True, indent=2))
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    from .web import run_ui

    return run_ui(host=args.host, port=args.port, open_browser=not args.no_browser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf2score",
        description="PDF sheet music -> Audiveris -> MusicXML (.mxl/.musicxml) for Cadence v1.2",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    convert = sub.add_parser("convert", help="convert one PDF and emit a QC JSON summary")
    convert.add_argument("pdf", help="input PDF path")
    convert.add_argument("--engine", choices=["audiveris", "homr"], default=None)
    convert.add_argument(
        "--out",
        default=None,
        help="output directory (default: <data dir>/output), or an explicit .mxl/.musicxml path",
    )
    convert.add_argument(
        "--format",
        choices=["mxl", "musicxml", "both"],
        default="mxl",
        help="output format (default: mxl)",
    )
    convert.add_argument("--timeout", type=int, default=None, help="engine timeout in seconds")
    convert.set_defaults(func=_cmd_convert)

    verify = sub.add_parser("verify", help="emit JSON QC summary for a MusicXML/.mxl file")
    verify.add_argument("file", help="path to .mxl, .musicxml, or .xml")
    verify.add_argument("--json", action="store_true", help="emit JSON summary (default)")
    verify.set_defaults(func=_cmd_verify)

    engines = sub.add_parser("engines", help="show engine availability as JSON")
    engines.set_defaults(func=_cmd_engines)

    ui = sub.add_parser("ui", help="launch the local-only web UI (127.0.0.1)")
    ui.add_argument("--host", default="127.0.0.1", help="loopback host (default: 127.0.0.1)")
    ui.add_argument("--port", type=int, default=8765, help="port (default: 8765)")
    ui.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ui.set_defaults(func=_cmd_ui)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
