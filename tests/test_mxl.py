from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf2score.mxl import (  # noqa: E402
    CONTAINER_PATH,
    MxlError,
    normalize_musicxml_bytes,
    pack_mxl,
    read_musicxml_bytes,
)
from pdf2score.verify import verify_file  # noqa: E402
from tests.test_verify import GOOD_EXPECTED  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
GOOD_XML = (FIXTURES / "good_piano.musicxml").read_bytes()


class MxlTests(unittest.TestCase):
    def test_pack_mxl_contract(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            dest = Path(td) / "nested dir" / "result.mxl"
            pack_mxl(GOOD_XML, dest)
            with zipfile.ZipFile(dest, "r") as zf:
                names = zf.namelist()
                self.assertEqual(names, [CONTAINER_PATH, "score.musicxml"])
                container = zf.read(CONTAINER_PATH).decode("utf-8")
                main = zf.read("score.musicxml")
            self.assertIn('full-path="score.musicxml"', container)
            self.assertNotIn("\\", container)
            self.assertNotIn("..", container)
            self.assertFalse(main.startswith(b"\xef\xbb\xbf"))
            self.assertTrue(main.startswith(b'<?xml version="1.0" encoding="UTF-8"?>'))
            self.assertEqual(ET.fromstring(main).tag, "score-partwise")
            self.assertEqual(read_musicxml_bytes(dest), normalize_musicxml_bytes(GOOD_XML))
            self.assertEqual(verify_file(dest), GOOD_EXPECTED)

    def test_bom_and_encoding_are_normalized(self) -> None:
        with_bom = b"\xef\xbb\xbf" + GOOD_XML.replace(
            b'encoding="UTF-8"', b'encoding="ISO-8859-1"', 1
        )
        normalized = normalize_musicxml_bytes(with_bom)
        self.assertFalse(normalized.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(normalized.startswith(b'<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertNotIn(b"ISO-8859-1", normalized)
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            dest = Path(td) / "bom.mxl"
            pack_mxl(with_bom, dest)
            with zipfile.ZipFile(dest, "r") as zf:
                main = zf.read("score.musicxml")
            self.assertFalse(main.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b'encoding="UTF-8"', main[:100])

    def test_rejects_non_partwise(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            with self.assertRaises(MxlError):
                pack_mxl(b'<score-timewise version="4.0"/>', Path(td) / "bad.mxl")

    def test_rejects_non_ascii_or_unsafe_rootfile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            dest = Path(td) / "bad.mxl"
            for name in ("乐谱.musicxml", "../evil.musicxml", "dir/score.musicxml", ""):
                with self.subTest(name=name):
                    with self.assertRaises(MxlError):
                        pack_mxl(GOOD_XML, dest, main_name=name)

    def test_chinese_and_space_path_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 测试 ") as td:
            dest = Path(td) / "输出 目录" / "结果 谱.mxl"
            pack_mxl(GOOD_XML, dest)
            self.assertTrue(dest.is_file())
            self.assertEqual(verify_file(dest), GOOD_EXPECTED)
            with zipfile.ZipFile(dest, "r") as zf:
                self.assertEqual(zf.namelist(), [CONTAINER_PATH, "score.musicxml"])


if __name__ == "__main__":
    unittest.main()
