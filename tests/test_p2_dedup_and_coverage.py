from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from pdf2score import cli, desktop, mxl, paths, verify, web  # noqa: E402
from pdf2score.engines import registry  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from tests.test_pipeline import GOOD_XML, FakeEngine  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
PDF_BYTES = b"%PDF-1.4\n% fake pdf for p2 tests\n%%EOF\n"


class EngineRegistryTests(unittest.TestCase):
    def test_list_build_and_probe_registry(self) -> None:
        self.assertEqual(registry.list_engine_names(), ("audiveris", "homr"))
        self.assertEqual(registry.build_engine("homr").name, "homr")
        self.assertEqual(registry.build_engine("AUDIVERIS").name, "audiveris")
        with self.assertRaises(ValueError):
            registry.build_engine("does-not-exist")

        with mock.patch(
            "pdf2score.engines.registry.resolve_audiveris_executable",
            return_value=(None, "missing"),
        ) as res_mock, mock.patch(
            "pdf2score.engines.registry.resolve_homr_executable",
            return_value=(None, "missing"),
        ) as homr_mock:
            statuses = registry.probe_all_engines()
        self.assertEqual(res_mock.call_count, 1)
        self.assertEqual(homr_mock.call_count, 1)
        by_name = {item["name"]: item for item in statuses}
        self.assertEqual(by_name["audiveris"]["source"], "missing")
        self.assertEqual(by_name["audiveris"]["message"], "Audiveris executable not detected")
        self.assertEqual(by_name["homr"]["source"], "missing")
        self.assertFalse(by_name["homr"]["available"])


class SingleParseAndSecurityTests(unittest.TestCase):
    def test_pipeline_parses_musicxml_only_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p2 ") as td:
            base = Path(td)
            root = base / "root"
            root.mkdir()
            pdf = base / "score.pdf"
            pdf.write_bytes(PDF_BYTES)
            real_fromstring = ET.fromstring
            with mock.patch(
                "xml.etree.ElementTree.fromstring", side_effect=real_fromstring
            ) as parse_mock:
                result = convert_pdf(
                    pdf,
                    engine=FakeEngine(GOOD_XML),
                    output=root / "output",
                    output_format="both",
                    root=root,
                )
            self.assertEqual(parse_mock.call_count, 1)
            self.assertEqual(result.summary["noteCount"], 10)

    def test_mxl_size_limit_rejects_oversized_member(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p2 ") as td:
            dest = Path(td) / "small.mxl"
            mxl.pack_mxl(GOOD_XML, dest)
            with self.assertRaises(mxl.MxlError):
                mxl.read_mxl_xml_bytes(dest, max_bytes=64)
            xml_path = Path(td) / "small.musicxml"
            xml_path.write_bytes(GOOD_XML)
            with self.assertRaises(mxl.MxlError):
                mxl.read_musicxml_bytes(xml_path, max_bytes=64)

    def test_verify_strips_whitespace_in_fingering(self) -> None:
        xml = GOOD_XML.replace(b"<fingering>1</fingering>", b"<fingering> 1 \n</fingering>", 1)
        summary = verify.verify_xml_bytes(xml)
        self.assertEqual(summary["validFingerings"], 10)
        self.assertEqual(summary["invalidFingerings"], 0)

    def test_stage_input_pdf_rejects_bad_header(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p2 ") as td:
            base = Path(td)
            fake_pdf = base / "fake.pdf"
            fake_pdf.write_bytes(b"NOT_A_PDF")
            with self.assertRaises(ValueError):
                paths.stage_input_pdf(fake_pdf, base / "job")


class CliCoverageTests(unittest.TestCase):
    def test_cli_engines_verify_and_convert_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cli2 ") as td:
            data = Path(td) / "data"
            pdf = Path(td) / "sample.pdf"
            pdf.write_bytes(PDF_BYTES)
            bad_pdf = Path(td) / "bad.pdf"
            bad_pdf.write_bytes(b"bad header")

            with mock.patch.dict(os.environ, {paths.DATA_DIR_ENV: str(data)}, clear=False):
                # engines
                buf = io.StringIO()
                with mock.patch(
                    "pdf2score.engines.registry.resolve_audiveris_executable",
                    return_value=(None, "missing"),
                ), mock.patch(
                    "pdf2score.engines.registry.resolve_homr_executable",
                    return_value=(None, "missing"),
                ), redirect_stdout(buf):
                    rc = cli.main(["engines"])
                self.assertEqual(rc, 0)
                self.assertEqual(len(json.loads(buf.getvalue())["engines"]), 2)

                # verify ok & missing
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["verify", str(FIXTURES / "good_piano.mxl"), "--json"])
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(buf.getvalue())["noteCount"], 10)

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["verify", str(Path(td) / "missing.mxl")])
                self.assertEqual(rc, 1)

                # convert: engine error -> 3
                buf = io.StringIO()
                with mock.patch(
                    "pdf2score.engines.registry.resolve_homr_executable",
                    return_value=(None, "missing"),
                ), redirect_stdout(buf):
                    rc = cli.main(["convert", str(pdf), "--engine", "homr"])
                self.assertEqual(rc, 3)

                # convert: bad header -> 1
                buf = io.StringIO()
                with mock.patch(
                    "pdf2score.engines.registry.resolve_homr_executable",
                    return_value=(None, "missing"),
                ), redirect_stdout(buf):
                    rc = cli.main(["convert", str(bad_pdf), "--engine", "homr"])
                self.assertEqual(rc, 1)

                # convert: success with --conflict rename -> 0
                out_dir = data / "output"
                with mock.patch(
                    "pdf2score.cli.build_engine", return_value=FakeEngine(GOOD_XML)
                ):
                    b1, b2 = io.StringIO(), io.StringIO()
                    with redirect_stdout(b1):
                        rc1 = cli.main(
                            ["convert", str(pdf), "--out", str(out_dir), "--conflict", "rename"]
                        )
                    with redirect_stdout(b2):
                        rc2 = cli.main(
                            ["convert", str(pdf), "--out", str(out_dir), "--conflict", "rename"]
                        )
                self.assertEqual((rc1, rc2), (0, 0))
                self.assertTrue(json.loads(b1.getvalue())["outputs"][0].endswith("sample.mxl"))
                self.assertTrue(json.loads(b2.getvalue())["outputs"][0].endswith("sample (2).mxl"))


class DesktopAndWebCoverageTests(unittest.TestCase):
    def test_desktop_helpers_and_private_window_ref(self) -> None:
        port = desktop.find_free_port()
        self.assertIsInstance(port, int)
        self.assertGreater(port, 0)
        self.assertTrue(desktop._looks_like_webview2_error(RuntimeError("WebView2 missing")))
        self.assertFalse(desktop._looks_like_webview2_error(RuntimeError("random failure")))

        api = desktop.DesktopApi()
        fake_window = SimpleNamespace(
            create_file_dialog=lambda *a, **k: (r"C:\Tools\Audiveris.exe",)
        )
        api.bind_window(fake_window)
        public_attrs = [name for name in vars(api) if not name.startswith("_")]
        self.assertEqual(public_attrs, [])
        fake_webview = SimpleNamespace(FileDialog=SimpleNamespace(OPEN=1))
        with mock.patch.dict(sys.modules, {"webview": fake_webview}):
            self.assertEqual(api.choose_audiveris(), r"C:\Tools\Audiveris.exe")

    def test_web_static_assets_and_413_cleanup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p2w ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = web.create_app(root=root, convert_fn=lambda *a, **k: None)
            with TestClient(app) as client:
                self.assertEqual(client.get("/static/app.css").status_code, 200)
                self.assertEqual(client.get("/static/app.js").status_code, 200)
                with mock.patch.object(web, "MAX_UPLOAD_BYTES", 64):
                    resp = client.post(
                        "/api/convert",
                        files={"file": ("big.pdf", PDF_BYTES + b"x" * 200, "application/pdf")},
                        data={"engine": "audiveris"},
                    )
                self.assertEqual(resp.status_code, 413)
                self.assertEqual(resp.json()["detail"]["code"], "FILE_TOO_LARGE")
                self.assertEqual(list((root / "work" / "web_uploads").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
