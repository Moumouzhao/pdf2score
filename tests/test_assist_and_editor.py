from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from pdf2score import ai_assist, catalog, paths, postprocess, preprocess, score_editor, verify, web  # noqa: E402
from pdf2score.engines.audiveris import AudiverisEngine  # noqa: E402
from pdf2score.models import EngineOptions  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from tests.test_pipeline import GOOD_XML, FakeEngine  # noqa: E402

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n2 0 obj\n<< /Type /Page >>\nendobj\n%%EOF\n"

TWO_PART_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>RH</part-name></score-part>
    <score-part id="P2"><part-name>LH</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note>
        <pitch><step>C</step><octave>5</octave></pitch>
        <duration>2</duration><voice>1</voice><type>half</type>
        <tie type="start"/>
        <notations><tied type="start"/><technical><fingering>l</fingering></technical></notations>
      </note>
      <note>
        <pitch><step>E</step><octave>5</octave></pitch>
        <duration>2</duration><voice>1</voice><type>half</type>
        <notations><technical><fingering>9</fingering></technical></notations>
      </note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes>
        <divisions>2</divisions>
        <key><fifths>0</fifths></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>F</sign><line>4</line></clef>
      </attributes>
      <note>
        <pitch><step>C</step><octave>3</octave></pitch>
        <duration>4</duration><voice>1</voice><type>half</type>
      </note>
      <note>
        <pitch><step>C</step><octave>0</octave></pitch>
        <duration>4</duration><voice>1</voice><type>half</type>
      </note>
    </measure>
  </part>
</score-partwise>
"""


class PreprocessAndOcrTests(unittest.TestCase):
    def test_parse_sheet_selection(self) -> None:
        self.assertEqual(preprocess.parse_sheet_selection(""), ())
        self.assertEqual(preprocess.parse_sheet_selection("1, 3-5 7"), ("1", "3-5", "7"))
        self.assertEqual(preprocess.parse_sheet_selection("2-2"), ("2",))
        for bad in ("0", "5-2", "abc", "-1"):
            with self.assertRaises(ValueError):
                preprocess.parse_sheet_selection(bad)

    def test_inspect_pdf_and_ocr_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score pre ") as td:
            pdf = Path(td) / "demo.pdf"
            pdf.write_bytes(PDF_BYTES)
            info = preprocess.inspect_pdf(pdf)
            self.assertEqual(info["pdfVersion"], "1.4")
            self.assertFalse(info["encrypted"])
            self.assertEqual(info["estimatedPages"], 2)

            tess = Path(td) / "tessdata"
            res_missing = preprocess.check_audiveris_ocr(tessdata_dir=tess)
            self.assertEqual(res_missing["status"], "missing_eng")
            self.assertFalse(res_missing["hasEnglish"])

            tess.mkdir()
            (tess / "eng.traineddata").write_bytes(b"fake traineddata")
            res_ok = preprocess.check_audiveris_ocr(tessdata_dir=tess)
            self.assertEqual(res_ok["status"], "ok")
            self.assertTrue(res_ok["hasEnglish"])

    def test_audiveris_passes_sheets_before_transcribe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score sh ") as td:
            base = Path(td)
            exe = base / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(PDF_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = AudiverisEngine(executable=exe)
            seen_cmd: list[str] = []

            class FakeProc:
                def __init__(self, cmd, **kwargs) -> None:
                    seen_cmd.extend(cmd)
                    self.pid = 123
                    self.returncode = 0
                    out_dir = job_dir / "audiveris_out"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "input.musicxml").write_bytes(GOOD_XML)
                    import io

                    self.stdout = io.StringIO("Version: 5.11.0\n")

                def poll(self) -> int:
                    return 0

            with mock.patch("pdf2score.engines.audiveris.subprocess.Popen", side_effect=FakeProc):
                engine.convert(pdf, job_dir, EngineOptions(timeout_seconds=10, sheets=("1", "3-4")))
            self.assertIn("-sheets", seen_cmd)
            self.assertLess(seen_cmd.index("-sheets"), seen_cmd.index("-transcribe"))


class PostprocessTests(unittest.TestCase):
    def test_merge_two_parts_and_auto_fix_all_issues(self) -> None:
        root = ET.fromstring(TWO_PART_XML)
        report = postprocess.postprocess_element(
            root,
            postprocess.PostprocessOptions(
                merge_piano_parts=True,
                fix_unmatched_ties=True,
                clean_fingerings=True,
                fix_out_of_range=True,
                default_tempo=92,
                title="Test Score",
            ),
        )
        self.assertTrue(report["mergedParts"])
        self.assertEqual(report["removedTies"], 1)
        self.assertEqual(report["fixedFingerings"], 1)
        self.assertEqual(report["removedFingerings"], 1)
        self.assertEqual(report["removedOutOfRange"], 1)
        self.assertEqual(report["tempoSet"], 92)

        summary = verify.verify_element(root)
        self.assertEqual(summary["partCount"], 1)
        self.assertEqual(summary["staffCount"], 2)
        self.assertEqual(summary["unmatchedTies"], 0)
        self.assertEqual(summary["validFingerings"], 1)
        self.assertEqual(summary["invalidFingerings"], 0)
        self.assertEqual(summary["outOfRangeNotes"], 0)
        self.assertTrue(summary["hasTempo"])
        self.assertEqual(summary["warnings"], [])


class ScoreEditorAndCompareTests(unittest.TestCase):
    def test_load_edit_compare_and_restore(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score ed ") as td:
            root = Path(td) / "root"
            out = root / "output"
            out.mkdir(parents=True)
            pdf = Path(td) / "demo.pdf"
            pdf.write_bytes(PDF_BYTES)
            convert_pdf(
                pdf,
                engine=FakeEngine(TWO_PART_XML),
                output=out,
                root=root,
                save_source_pdf=True,
            )
            self.assertTrue(paths.source_pdf_path(root, "demo.mxl").is_file())
            before = score_editor.load_score_model(out / "demo.mxl")
            self.assertGreater(len(before["diagnostics"]), 0)
            first_note = next(
                n for n in before["measures"][0]["notes"] if not n["isRest"]
            )

            edited = score_editor.apply_score_edits(
                root,
                "demo.mxl",
                {
                    "noteUpdates": [
                        {"id": first_note["id"], "step": "D", "octave": 5, "fingering": "2"}
                    ],
                    "meta": {"tempo": 112, "keyFifths": 2},
                    "autoFix": True,
                },
            )
            self.assertTrue(edited["ok"])
            self.assertTrue(edited["hasBackup"])
            self.assertEqual(edited["model"]["meta"]["tempo"], 112.0)
            self.assertEqual(edited["model"]["meta"]["keyFifths"], 2)
            self.assertEqual(edited["model"]["summary"]["partCount"], 1)

            diff = score_editor.compare_scores(
                out / "demo.mxl", paths.backup_mxl_path(root, "demo.mxl")
            )
            self.assertEqual(diff["diffMeasureCount"], 1)

            restored = score_editor.restore_original(root, "demo.mxl")
            self.assertEqual(restored["model"]["summary"]["partCount"], 2)


class AiAssistTests(unittest.TestCase):
    def test_unconfigured_and_mocked_gemini_metadata(self) -> None:
        model = score_editor.load_score_model(ROOT / "tests" / "fixtures" / "good_piano.mxl")
        with self.assertRaises(ai_assist.AiAssistError) as ctx:
            ai_assist.run_ai_assist("metadata", model, ai_config={"enabled": False})
        self.assertEqual(ctx.exception.code, "AI_NOT_CONFIGURED")

        fake_reply = json.dumps(
            {
                "title": "Sample Song",
                "tempoBpm": 88,
                "keyFifths": -1,
                "timeBeats": 3,
                "timeBeatType": 4,
                "notes": "extracted from page 1",
            }
        )
        with mock.patch("pdf2score.ai_assist._call_gemini", return_value=fake_reply):
            res = ai_assist.run_ai_assist(
                "metadata",
                model,
                ai_config={"enabled": True, "provider": "gemini", "apiKey": "secret-key-1234"},
            )
        self.assertEqual(res["metadata"]["tempoBpm"], 88)
        self.assertEqual(res["metadata"]["keyFifths"], -1)
        redacted = ai_assist.public_ai_settings(
            {"ai_assist": {"enabled": True, "provider": "gemini", "apiKey": "secret-key-1234"}}
        )
        self.assertTrue(redacted["hasApiKey"])
        self.assertNotIn("secret-key-1234", json.dumps(redacted))


class WebAssistAndEditorApiTests(unittest.TestCase):
    def test_end_to_end_score_editor_and_env_endpoints(self) -> None:
        def fake_convert(pdf_path: Path, **kwargs: Any):
            return convert_pdf(
                pdf_path,
                engine=FakeEngine(TWO_PART_XML),
                output=kwargs["output"],
                output_format="mxl",
                root=kwargs["root"],
                sheets=kwargs.get("sheets", ()),
                auto_fix=kwargs.get("auto_fix", False),
                postprocess_options=kwargs.get("postprocess_options"),
                save_source_pdf=kwargs.get("save_source_pdf", False),
            )

        with tempfile.TemporaryDirectory(prefix="pdf2score w3 ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = web.create_app(root=root, convert_fn=fake_convert)
            with TestClient(app) as client:
                self.assertEqual(client.get("/static/editor.css").status_code, 200)
                self.assertEqual(client.get("/static/editor.js").status_code, 200)
                self.assertIn("ocr", client.get("/api/diagnostics/env").json())

                resp = client.post(
                    "/api/convert",
                    files={"file": ("测试曲谱.pdf", PDF_BYTES, "application/pdf")},
                    data={
                        "engine": "audiveris",
                        "autoFix": "true",
                        "defaultTempo": "96",
                        "sheets": "1-2",
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                job_id = resp.json()["jobId"]
                deadline = time.time() + 6.0
                job = {}
                while time.time() < deadline:
                    job = client.get(f"/api/jobs/{job_id}").json()
                    if job["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(job["status"], "succeeded", job)
                self.assertEqual(job["summary"]["partCount"], 1)
                self.assertEqual(job["summary"]["staffCount"], 2)
                self.assertTrue(job["summary"]["hasTempo"])

                out_file = job["outputFile"]
                score = client.get("/api/score", params={"file": out_file}).json()
                self.assertTrue(score["hasSourcePdf"])
                self.assertNotIn("<score-partwise", json.dumps(score))
                src_pdf = client.get(score["sourcePdfUrl"])
                self.assertEqual(src_pdf.status_code, 200)
                self.assertEqual(src_pdf.headers.get("content-type"), "application/pdf")

                # Edit tempo -> compare against backup -> restore
                ed = client.post(
                    "/api/score/edit",
                    json={"outputFile": out_file, "meta": {"tempo": 120}},
                )
                self.assertEqual(ed.status_code, 200, ed.text)
                self.assertEqual(ed.json()["model"]["meta"]["tempo"], 120.0)
                cmp_res = client.post(
                    "/api/score/compare",
                    json={"outputFile": out_file, "against": "backup"},
                )
                self.assertEqual(cmp_res.status_code, 200)
                res_back = client.post("/api/score/restore", json={"outputFile": out_file})
                self.assertEqual(res_back.status_code, 200)
                self.assertEqual(res_back.json()["model"]["meta"]["tempo"], 96.0)

                # AI settings redaction & unconfigured response
                ai_save = client.post(
                    "/api/settings/ai",
                    json={"enabled": True, "provider": "gemini", "apiKey": "my-secret-9876"},
                )
                self.assertEqual(ai_save.status_code, 200)
                self.assertNotIn("my-secret-9876", json.dumps(ai_save.json()))
                self.assertTrue(ai_save.json()["aiAssist"]["hasApiKey"])
                ai_clear = client.post(
                    "/api/settings/ai", json={"enabled": False, "clearApiKey": True}
                )
                self.assertFalse(ai_clear.json()["aiAssist"]["hasApiKey"])
                ai_call = client.post(
                    "/api/score/ai-assist",
                    json={"outputFile": out_file, "mode": "metadata"},
                )
                self.assertEqual(ai_call.status_code, 400)
                self.assertEqual(ai_call.json()["detail"]["code"], "AI_NOT_CONFIGURED")

                # Poetic dual-theme UI & zero-external-CDN check
                html = client.get("/").text
                css = client.get("/static/app.css").text
                app_js = client.get("/static/app.js").text
                ed_css = client.get("/static/editor.css").text
                ed_js = client.get("/static/editor.js").text
                self.assertIn('data-theme="amber"', html)
                self.assertIn("themeToggleBtn", html)
                self.assertIn("editorOverlay", html)
                self.assertIn("拾谱", html)
                self.assertIn("ScoreLoom", html)
                self.assertNotIn("本地印刷谱 → MusicXML · 静谧转译，对接 Cadence 落韵", html)
                self.assertNotIn("暖琥珀书房", html)
                self.assertNotIn("冰青圣殿", html)
                self.assertIn("浅色", app_js)
                self.assertIn("深色", app_js)
                self.assertNotIn("暖琥珀书房", app_js)
                self.assertNotIn("冰青圣殿", app_js)
                self.assertIn('data-theme="sanctuary"', css)
                self.assertIn("#F9CE73", css)
                self.assertIn("#6FD6D3", css)
                self.assertIn("#8C3632", css)
                self.assertIn("addNotes", ed_js)
                self.assertIn("ArrowUp", ed_js)
                for asset_text in (html, css, ed_css):
                    self.assertNotIn("https://", asset_text)
                    self.assertNotIn("http://", asset_text)


if __name__ == "__main__":
    unittest.main()
