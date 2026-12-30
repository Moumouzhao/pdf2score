from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf2score import catalog  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from tests.test_pipeline import GOOD_XML, FakeEngine  # noqa: E402
from tests.test_verify import GOOD_EXPECTED  # noqa: E402

SAMPLE_SUMMARY = {
    "format": "score-partwise",
    "partCount": 2,
    "staffCount": 2,
    "measureCount": 31,
    "noteCount": 332,
    "hasTempo": False,
    "validFingerings": 0,
    "invalidFingerings": 0,
    "outOfRangeNotes": 0,
    "unmatchedTies": 0,
    "warnings": ["missing <key>", "missing <sound tempo>"],
}


class CatalogTests(unittest.TestCase):
    def test_historical_artifact_detected_without_touching_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            out = Path(td) / "output"
            out.mkdir()
            hist = out / "score-86475122.mxl"
            hist.write_bytes(b"PK\x03\x04historical")
            entries = catalog.list_entries(out)
            self.assertEqual(len(entries), 1)
            entry = entries[0]
            self.assertEqual(entry["outputFile"], "score-86475122.mxl")
            self.assertTrue(entry["historical"])
            self.assertEqual(entry["originalName"], "")
            self.assertEqual(entry["displayTitle"], "score-86475122")
            self.assertTrue(entry["exists"])
            self.assertTrue(hist.is_file())
            self.assertFalse((out / "index.json").exists())

    def test_register_preserves_chinese_space_names_and_writes_utf8_no_bom(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            out = Path(td) / "output"
            out.mkdir()
            artifact = out / "score-abc12345.mxl"
            artifact.write_bytes(b"PK\x03\x04data")
            record = catalog.register_conversion(
                out,
                artifact,
                original_name="大鱼海棠（新手入门版）含指法.pdf",
                engine="audiveris",
                engine_version="5.11.0",
                elapsed_seconds=21.664,
                summary=SAMPLE_SUMMARY,
            )
            self.assertEqual(record["outputFile"], "score-abc12345.mxl")
            self.assertEqual(record["originalName"], "大鱼海棠（新手入门版）含指法.pdf")
            self.assertEqual(record["displayTitle"], "大鱼海棠（新手入门版）含指法")
            self.assertEqual(record["elapsedSec"], 21.66)
            self.assertEqual(record["sizeBytes"], 8)
            self.assertEqual(record["warnings"], SAMPLE_SUMMARY["warnings"])

            index = out / "index.json"
            raw = index.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            parsed = json.loads(raw.decode("utf-8"))
            self.assertEqual(parsed["entries"][0]["originalName"], record["originalName"])
            self.assertEqual(
                [p.name for p in out.glob("*.tmp-*")], [], "no temp file left behind"
            )

            # upsert: registering the same artifact again replaces the record
            catalog.register_conversion(
                out,
                artifact,
                original_name="新名字 样张.pdf",
                engine="audiveris",
                summary=SAMPLE_SUMMARY,
            )
            entries = catalog.list_entries(out)
            self.assertEqual(len([e for e in entries if e["outputFile"] == "score-abc12345.mxl"]), 1)
            self.assertEqual(entries[0]["originalName"], "新名字 样张.pdf")

    def test_rename_display_title_for_historical_and_new(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            out = Path(td) / "output"
            out.mkdir()
            (out / "score-86475122.mxl").write_bytes(b"PK\x03\x04x")
            entry = catalog.update_display_title(out, "score-86475122.mxl", "大鱼海棠（新手入门版）")
            self.assertEqual(entry["displayTitle"], "大鱼海棠（新手入门版）")
            self.assertEqual(entry["originalName"], "")
            self.assertTrue(entry["historical"])
            entries = catalog.list_entries(out)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["displayTitle"], "大鱼海棠（新手入门版）")
            with self.assertRaises(catalog.CatalogError):
                catalog.update_display_title(out, "score-86475122.mxl", "   ")
            with self.assertRaises(catalog.CatalogError):
                catalog.update_display_title(out, "../escape.mxl", "x")
            with self.assertRaises(FileNotFoundError):
                catalog.update_display_title(out, "missing.mxl", "x")

    def test_delete_record_only_hides_historical_and_keeps_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            out = Path(td) / "output"
            out.mkdir()
            hist = out / "score-86475122.mxl"
            hist.write_bytes(b"PK\x03\x04x")
            result = catalog.delete_entry(out, "score-86475122.mxl", delete_file=False)
            self.assertFalse(result["fileDeleted"])
            self.assertTrue(hist.is_file())
            self.assertEqual(catalog.list_entries(out), [])
            # re-registering the same artifact clears the ignore flag
            reg = out / "score-deadbeef.mxl"
            reg.write_bytes(b"PK\x03\x04y")
            catalog.register_conversion(
                out, reg, original_name="a.pdf", engine="audiveris", summary=SAMPLE_SUMMARY
            )
            self.assertEqual(len(catalog.list_entries(out)), 1)
            catalog.delete_entry(out, "score-86475122.mxl", delete_file=True)
            self.assertFalse(hist.exists())
            self.assertEqual(len(catalog.list_entries(out)), 1)

    def test_delete_with_file_and_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            base = Path(td)
            out = base / "output"
            out.mkdir()
            secret = base / "secret.mxl"
            secret.write_bytes(b"secret")
            target = out / "score-11112222.mxl"
            target.write_bytes(b"PK\x03\x04z")
            for bad in ("../secret.mxl", "..\\secret.mxl", str(secret), "sub/../../secret.mxl"):
                with self.assertRaises(catalog.CatalogError):
                    catalog.delete_entry(out, bad, delete_file=True)
                with self.assertRaises(catalog.CatalogError):
                    catalog.resolve_artifact(out, bad)
            self.assertTrue(secret.is_file())
            result = catalog.delete_entry(out, "score-11112222.mxl", delete_file=True)
            self.assertTrue(result["fileDeleted"])
            self.assertFalse(target.exists())
            self.assertEqual(catalog.list_entries(out), [])

    def test_nested_artifact_relative_path_and_suffix_validation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            out = Path(td) / "output"
            sub = out / "中文 回归"
            sub.mkdir(parents=True)
            nested = sub / "score-b4cd7b12.mxl"
            nested.write_bytes(b"PK\x03\x04nested")
            record = catalog.register_conversion(
                out, nested, original_name="测试 样张.pdf", engine="audiveris", summary=SAMPLE_SUMMARY
            )
            self.assertEqual(record["outputFile"], "中文 回归/score-b4cd7b12.mxl")
            target = catalog.resolve_artifact(out, record["outputFile"])
            self.assertEqual(target, nested.resolve())
            with self.assertRaises(catalog.CatalogError):
                catalog.normalize_rel_path("index.json")
            with self.assertRaises(catalog.CatalogError):
                catalog.normalize_rel_path("a/../../b.mxl")

    def test_pipeline_conversion_registers_catalog_entry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cat ") as td:
            base = Path(td)
            root = base / "root"
            root.mkdir()
            sample = base / "大鱼海棠 含指法.pdf"
            sample.write_bytes(b"%PDF-1.4\n%%EOF\n")
            result = convert_pdf(
                sample,
                engine=FakeEngine(GOOD_XML),
                output=root / "output",
                output_format="mxl",
                root=root,
            )
            entries = catalog.list_entries(root / "output")
            self.assertEqual(len(entries), 1)
            entry = entries[0]
            self.assertEqual(entry["outputFile"], "大鱼海棠 含指法.mxl")
            self.assertEqual(entry["outputFile"], result.outputs[0].name)
            self.assertEqual(entry["originalName"], "大鱼海棠 含指法.pdf")
            self.assertEqual(entry["displayTitle"], "大鱼海棠 含指法")
            self.assertEqual(entry["engine"], "fake")
            self.assertEqual(entry["summary"], GOOD_EXPECTED)
            self.assertFalse(entry["historical"])
            self.assertIn("catalog=OK:" + entry["outputFile"], result.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
