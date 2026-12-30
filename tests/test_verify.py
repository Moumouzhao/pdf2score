from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf2score.verify import SUMMARY_KEYS, verify_file  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
GOOD_EXPECTED = {
    "format": "score-partwise",
    "partCount": 1,
    "staffCount": 2,
    "measureCount": 2,
    "noteCount": 10,
    "hasTempo": True,
    "validFingerings": 10,
    "invalidFingerings": 0,
    "outOfRangeNotes": 0,
    "unmatchedTies": 0,
    "warnings": [],
}


class VerifyTests(unittest.TestCase):
    def test_good_musicxml(self) -> None:
        summary = verify_file(FIXTURES / "good_piano.musicxml")
        self.assertEqual(summary, GOOD_EXPECTED)
        self.assertEqual(tuple(summary.keys()), SUMMARY_KEYS)

    def test_good_mxl(self) -> None:
        summary = verify_file(FIXTURES / "good_piano.mxl")
        self.assertEqual(summary, GOOD_EXPECTED)

    def test_missing_tempo(self) -> None:
        summary = verify_file(FIXTURES / "missing_tempo.musicxml")
        self.assertEqual(
            summary,
            {
                "format": "score-partwise",
                "partCount": 1,
                "staffCount": 2,
                "measureCount": 1,
                "noteCount": 2,
                "hasTempo": False,
                "validFingerings": 2,
                "invalidFingerings": 0,
                "outOfRangeNotes": 0,
                "unmatchedTies": 0,
                "warnings": ["missing <sound tempo>"],
            },
        )

    def test_bad_fingering(self) -> None:
        summary = verify_file(FIXTURES / "bad_fingering.musicxml")
        self.assertEqual(summary["noteCount"], 6)
        self.assertEqual(summary["validFingerings"], 1)
        self.assertEqual(summary["invalidFingerings"], 4)
        self.assertEqual(summary["warnings"], ["invalid fingerings: 4"])

    def test_out_of_range(self) -> None:
        summary = verify_file(FIXTURES / "out_of_range.musicxml")
        self.assertEqual(summary["noteCount"], 6)
        self.assertEqual(summary["validFingerings"], 6)
        self.assertEqual(summary["outOfRangeNotes"], 3)
        self.assertEqual(summary["warnings"], ["out-of-range notes: 3"])

    def test_unmatched_tie(self) -> None:
        summary = verify_file(FIXTURES / "unmatched_tie.musicxml")
        self.assertEqual(summary["measureCount"], 2)
        self.assertEqual(summary["noteCount"], 5)
        self.assertEqual(summary["unmatchedTies"], 2)
        self.assertEqual(summary["warnings"], ["unmatched ties: 2"])

    def test_non_partwise_root_is_reported_not_raised(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            path = Path(td) / "timewise.musicxml"
            path.write_text('<score-timewise version="4.0"/>', encoding="utf-8")
            summary = verify_file(path)
        self.assertEqual(summary["format"], "score-timewise")
        self.assertEqual(summary["partCount"], 0)
        self.assertEqual(
            summary["warnings"],
            ["root element is not score-partwise", "no parts found"],
        )

    def test_entrypoint_prints_only_json(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                str(ROOT / "verify_musicxml.py"),
                str(FIXTURES / "good_piano.mxl"),
                "--json",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), GOOD_EXPECTED)
        self.assertNotIn("<?xml", completed.stdout)
        self.assertNotIn("<score-partwise", completed.stdout)
        self.assertNotIn("<note", completed.stdout)


if __name__ == "__main__":
    unittest.main()
