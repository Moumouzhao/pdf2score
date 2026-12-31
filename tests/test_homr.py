from __future__ import annotations

import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from pdf2score import catalog, config, paths, web  # noqa: E402
from pdf2score.engines import homr as homr_mod  # noqa: E402
from pdf2score.engines.base import EngineError, OmrEngine  # noqa: E402
from pdf2score.engines.homr import HomrEngine, _HomrProgressParser  # noqa: E402
from pdf2score.models import EngineOptions, EngineResult, EngineStatus  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402

GOOD_XML = (ROOT / "tests" / "fixtures" / "good_piano.musicxml").read_bytes()
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PDF_BYTES = b"%PDF-1.4\n%%EOF\n"


class _FakeHomrPipelineEngine(OmrEngine):
    name = "homr"

    def probe(self) -> EngineStatus:
        return EngineStatus(
            name=self.name, installed=True, available=True, version="1.0.0-test", message="ok"
        )

    def convert(self, pdf: Path, job_dir: Path, options: EngineOptions) -> EngineResult:
        out_dir = Path(job_dir) / "homr_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = out_dir / "input.musicxml"
        raw.write_bytes(GOOD_XML)
        log = Path(job_dir) / "engine_run.log"
        log.write_text("homr fake log\n", encoding="utf-8")
        return EngineResult(
            engine=self.name,
            version="1.0.0-test",
            raw_xml=raw,
            raw_format="musicxml",
            log_path=log,
            duration_seconds=0.05,
            returncode=0,
        )


class HomrConfigAndProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        homr_mod.clear_probe_cache()

    def test_resolve_homr_executable_priority(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score homr ") as td:
            base = Path(td)
            data_dir = base / "data"
            s_exe = base / "from_settings.exe"
            e_exe = base / "from_env.exe"
            c_exe = base / "from_cfg.exe"
            p_exe = base / "from_path.exe"
            st_exe = base / "from_std.exe"
            for f in (s_exe, e_exe, c_exe, p_exe, st_exe):
                f.write_bytes(b"MZ")

            cfg = config.AppConfig(homr_executable=str(c_exe), homr_enabled=True)
            config.save_settings({"homr_path": str(s_exe)}, data_dir)

            self.assertEqual(
                config.resolve_homr_executable(
                    cfg,
                    data_dir=data_dir,
                    env={config.HOMR_ENV: str(e_exe)},
                    which=lambda _: str(p_exe),
                    standard_candidates=[st_exe],
                ),
                (s_exe.resolve(), "settings"),
            )
            self.assertEqual(
                config.resolve_homr_executable(
                    cfg,
                    data_dir=base / "empty",
                    env={config.HOMR_ENV: str(e_exe)},
                    which=lambda _: str(p_exe),
                    standard_candidates=[st_exe],
                ),
                (e_exe.resolve(), "env"),
            )
            self.assertEqual(
                config.resolve_homr_executable(
                    cfg,
                    data_dir=base / "empty",
                    env={},
                    which=lambda _: str(p_exe),
                    standard_candidates=[st_exe],
                ),
                (c_exe.resolve(), "config"),
            )
            cfg_empty = config.AppConfig(homr_executable="", homr_enabled=True)
            self.assertEqual(
                config.resolve_homr_executable(
                    cfg_empty,
                    data_dir=base / "empty",
                    env={},
                    which=lambda n: str(p_exe) if n == "homr.exe" else None,
                    standard_candidates=[st_exe],
                ),
                (p_exe.resolve(), "PATH"),
            )
            self.assertEqual(
                config.resolve_homr_executable(
                    cfg_empty,
                    data_dir=base / "empty",
                    env={},
                    which=lambda _: None,
                    standard_candidates=[st_exe],
                ),
                (st_exe.resolve(), "standard"),
            )
            self.assertEqual(
                config.resolve_homr_executable(
                    cfg_empty,
                    data_dir=base / "empty",
                    env={},
                    which=lambda _: None,
                    standard_candidates=[base / "missing.exe"],
                ),
                (None, "missing"),
            )

    def test_probe_reads_version_from_metadata_and_caches(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score homr ") as td:
            venv = Path(td) / ".venv-homr"
            exe = venv / "Scripts" / "homr.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ fake")
            meta = venv / "Lib" / "site-packages" / "homr-1.0.0.dist-info" / "METADATA"
            meta.parent.mkdir(parents=True)
            meta.write_text("Name: homr\nVersion: 1.0.0\n", encoding="utf-8")

            engine = HomrEngine(exe)
            completed = mock.Mock(returncode=0, stdout="usage: homer [-h] [image ...]", stderr="")
            with mock.patch("pdf2score.engines.homr.subprocess.run", return_value=completed) as run_mock:
                s1 = engine.probe()
                s2 = engine.probe()
                self.assertEqual(run_mock.call_count, 1)
                self.assertTrue(s1.installed and s1.available)
                self.assertEqual(s1.version, "1.0.0")
                self.assertEqual(s2.version, "1.0.0")
                s3 = engine.probe(force=True)
                self.assertEqual(run_mock.call_count, 2)
                self.assertTrue(s3.available)


class HomrConvertTests(unittest.TestCase):
    def test_progress_parser_maps_real_lines(self) -> None:
        parser = _HomrProgressParser()
        self.assertIn("下载 ONNX", parser.feed("Downloading 6 models - this is only required once") or "")
        self.assertIsNone(parser.feed("Downloading 6 models - this is only required once"))
        self.assertIn("符头", parser.feed("Creating bounds for noteheads") or "")
        self.assertIn("五线谱", parser.feed("Creating bounds for staff_fragments") or "")
        self.assertIn("谱号", parser.feed("Creating bounds for clefs_keys") or "")
        self.assertIn("大谱表", parser.feed("Staffs 0 and 1 (from the top): same_system") or "")
        self.assertIn("MusicXML", parser.feed("Saved the generated musicxml at input.musicxml") or "")

    def test_convert_png_progress_and_unsupported_sheets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score homr ") as td:
            base = Path(td)
            exe = base / "homr.exe"
            exe.write_bytes(b"MZ fake")
            img = base / "input.png"
            img.write_bytes(PNG_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = HomrEngine(exe)

            with self.assertRaises(EngineError) as ctx:
                engine.convert(img, job_dir, EngineOptions(sheets=("1-2",)))
            self.assertEqual(ctx.exception.code, "UNSUPPORTED_OPTION")

            seen: list[str] = []
            stages: list[str] = []

            class FakeProc:
                def __init__(self, cmd, **kwargs) -> None:
                    seen.extend(cmd)
                    self.pid = 456
                    self.returncode = 0
                    work_in = Path(cmd[-1])
                    self.assert_out = work_in.parent
                    (self.assert_out / "input.musicxml").write_bytes(GOOD_XML)
                    self.stdout = io.StringIO(
                        "Creating bounds for noteheads\n"
                        "Saved the generated musicxml at input.musicxml\n"
                    )

                def poll(self) -> int:
                    return 0

            with mock.patch("pdf2score.engines.homr.subprocess.Popen", side_effect=FakeProc):
                res = engine.convert(
                    img, job_dir, EngineOptions(timeout_seconds=10, on_progress=stages.append)
                )
            self.assertEqual(res.engine, "homr")
            self.assertEqual(res.raw_format, "musicxml")
            self.assertEqual(res.raw_xml.parent.name, "homr_out")
            self.assertTrue(any("符头" in s for s in stages))

    def test_convert_cancel_timeout_and_no_staffs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score homr ") as td:
            base = Path(td)
            exe = base / "homr.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(PDF_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = HomrEngine(exe)

            # no staffs error
            class NoStaffProc:
                def __init__(self, cmd, **kwargs) -> None:
                    self.pid = 10
                    self.returncode = 2
                    self.stdout = io.StringIO("No staffs found on any page\n")

                def poll(self) -> int:
                    return 2

            with mock.patch("pdf2score.engines.homr.subprocess.Popen", side_effect=NoStaffProc):
                with self.assertRaises(EngineError) as ctx:
                    engine.convert(pdf, job_dir, EngineOptions(timeout_seconds=5))
            self.assertIn("五线谱", ctx.exception.message)

            # cancel
            class HangProc:
                def __init__(self, cmd, **kwargs) -> None:
                    self.pid = 11
                    self.returncode = None
                    self.stdout = io.StringIO("")

                def poll(self):
                    return None

            ev = threading.Event()
            threading.Timer(0.15, ev.set).start()
            with mock.patch("pdf2score.engines.homr.subprocess.Popen", side_effect=HangProc), mock.patch(
                "pdf2score.engines.homr.terminate_process_tree"
            ) as kill_mock:
                with self.assertRaises(EngineError) as ctx:
                    engine.convert(pdf, job_dir, EngineOptions(timeout_seconds=5, cancel_event=ev))
            self.assertEqual(ctx.exception.code, "ENGINE_CANCELLED")
            kill_mock.assert_called_once()


class HomrWebAndImageTests(unittest.TestCase):
    def test_settings_homr_image_convert_and_cleanup(self) -> None:
        def fake_convert(input_path: Path, **kwargs: Any):
            return convert_pdf(
                input_path,
                engine=_FakeHomrPipelineEngine(),
                output=kwargs["output"],
                output_format="mxl",
                root=kwargs["root"],
                save_source_pdf=kwargs.get("save_source_pdf", False),
            )

        with tempfile.TemporaryDirectory(prefix="pdf2score hweb ") as td:
            root = Path(td) / "root"
            root.mkdir()
            fake_exe = Path(td) / "homr.exe"
            fake_exe.write_bytes(b"MZ fake")
            app = web.create_app(root=root, convert_fn=fake_convert)
            with TestClient(app) as client:
                # reject invalid homr path
                bad = client.post("/api/settings/homr", json={"path": str(Path(td) / "nope.exe")})
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(bad.json()["detail"]["code"], "INVALID_HOMR_PATH")

                # persist valid homr path
                with mock.patch.object(HomrEngine, "probe") as probe_mock:
                    probe_mock.return_value = EngineStatus(
                        name="homr", installed=True, available=True, version="1.0.0", message="ok"
                    )
                    saved = client.post("/api/settings/homr", json={"path": str(fake_exe)})
                self.assertEqual(saved.status_code, 200)
                self.assertTrue(saved.json()["homrAvailable"])
                self.assertEqual(saved.json()["settings"]["homrSource"], "settings")

                # audiveris rejects PNG
                rej = client.post(
                    "/api/convert",
                    files={"file": ("photo.png", PNG_BYTES, "image/png")},
                    data={"engine": "audiveris"},
                )
                self.assertEqual(rej.status_code, 400)
                self.assertEqual(rej.json()["detail"]["code"], "INVALID_PDF")

                # homr rejects corrupt PNG header
                corrupt = client.post(
                    "/api/convert",
                    files={"file": ("bad.png", b"not-a-png", "image/png")},
                    data={"engine": "homr"},
                )
                self.assertEqual(corrupt.status_code, 400)
                self.assertEqual(corrupt.json()["detail"]["code"], "INVALID_INPUT")

                # homr accepts valid PNG & stores source image served as image/png
                ok = client.post(
                    "/api/convert",
                    files={"file": ("拍照谱.png", PNG_BYTES, "image/png")},
                    data={"engine": "homr"},
                )
                self.assertEqual(ok.status_code, 200, ok.text)
                job_id = ok.json()["jobId"]
                deadline = time.time() + 5.0
                job = {}
                while time.time() < deadline:
                    job = client.get(f"/api/jobs/{job_id}").json()
                    if job["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(job["status"], "succeeded", job)
                out_file = job["outputFile"]

                score = client.get("/api/score", params={"file": out_file}).json()
                self.assertTrue(score["hasSourcePdf"])
                self.assertEqual(score["sourceKind"], "image")
                img_resp = client.get(score["sourcePdfUrl"])
                self.assertEqual(img_resp.status_code, 200)
                self.assertEqual(img_resp.headers.get("content-type"), "image/png")

                # delete file cleans linked source image too
                src_path = paths.source_media_path(root, out_file, ".png")
                self.assertTrue(src_path.is_file())
                catalog.delete_entry(root / "output", out_file, delete_file=True)
                self.assertFalse(src_path.exists())

                # UI contains homr config controls
                html = client.get("/").text
                self.assertIn("homrBox", html)
                self.assertIn("toggleHomrBtn", html)
                self.assertIn("edSourceImg", html)


if __name__ == "__main__":
    unittest.main()
