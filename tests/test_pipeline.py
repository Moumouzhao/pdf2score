from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf2score.engines.base import EngineError, OmrEngine  # noqa: E402
from pdf2score.engines.homr import HomrEngine  # noqa: E402
from pdf2score.models import EngineOptions, EngineResult, EngineStatus  # noqa: E402
from pdf2score.paths import natural_stem, read_text, safe_ascii_stem, tail_lines  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from pdf2score.verify import verify_file  # noqa: E402
from tests.test_verify import GOOD_EXPECTED  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
GOOD_XML = (FIXTURES / "good_piano.musicxml").read_bytes()


class FakeEngine(OmrEngine):
    name = "fake"

    def __init__(self, raw_xml: bytes) -> None:
        self.raw_xml = raw_xml
        self.seen_pdf: Path | None = None
        self.seen_job_dir: Path | None = None

    def probe(self) -> EngineStatus:
        return EngineStatus(
            name=self.name,
            installed=True,
            available=True,
            version="0.0-test",
            executable="fake-engine",
            message="ok",
        )

    def convert(
        self,
        pdf: Path,
        job_dir: Path,
        options: EngineOptions,
    ) -> EngineResult:
        self.seen_pdf = Path(pdf)
        self.seen_job_dir = Path(job_dir)
        out_dir = Path(job_dir) / "fake_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = out_dir / "input.musicxml"
        raw.write_bytes(self.raw_xml)
        log = Path(job_dir) / "engine_run.log"
        log.write_text(
            "\n".join(f"fake engine log line {i:02d}" for i in range(1, 46)) + "\n",
            encoding="utf-8",
        )
        return EngineResult(
            engine=self.name,
            version="0.0-test",
            raw_xml=raw,
            raw_format="musicxml",
            log_path=log,
            duration_seconds=0.01,
            returncode=0,
        )


class PathAndPipelineTests(unittest.TestCase):
    def test_safe_ascii_stem_and_tail_lines(self) -> None:
        chinese = safe_ascii_stem("钢琴 曲谱")
        self.assertRegex(chinese, r"^score-[0-9a-f]{8}$")
        self.assertEqual(safe_ascii_stem("My Score (1)"), "My_Score_1")
        self.assertEqual(natural_stem("钢琴 曲谱"), "钢琴 曲谱")
        self.assertEqual(natural_stem('a/b:c*d?"e"'), "a_b_c_d_e_")
        self.assertEqual(natural_stem("CON"), "_CON")
        self.assertEqual(natural_stem("  . "), safe_ascii_stem("  . "))
        self.assertEqual(tail_lines("a\nb\nc", 2), ["b", "c"])
        self.assertEqual(tail_lines("", 40), [])

    def test_chinese_space_pdf_and_output_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 路径 测试 ") as td:
            base = Path(td)
            project_root = base / "项目 根"
            project_root.mkdir()
            sample = base / "输入 样张 中文" / "钢琴 谱 示例.pdf"
            sample.parent.mkdir()
            sample.write_bytes(b"%PDF-1.4\n% fake pdf for path tests\n%%EOF\n")
            out_dir = base / "输出 中文 目录"
            engine = FakeEngine(GOOD_XML)

            result = convert_pdf(
                sample,
                engine=engine,
                output=out_dir,
                output_format="mxl",
                root=project_root,
            )

            self.assertIsNotNone(engine.seen_pdf)
            self.assertEqual(engine.seen_pdf.name, "input.pdf")
            relative_job = engine.seen_job_dir.relative_to(project_root)
            self.assertTrue(str(relative_job).isascii())
            self.assertEqual(len(result.outputs), 1)
            target = result.outputs[0]
            self.assertEqual(target.name, "钢琴 谱 示例.mxl")
            self.assertTrue(target.is_file())
            self.assertIn("输出 中文 目录", str(target))
            self.assertEqual(result.summary, GOOD_EXPECTED)
            self.assertEqual(verify_file(target), GOOD_EXPECTED)

            self.assertTrue(result.log_path.is_file())
            log_text = read_text(result.log_path)
            self.assertIn("fake engine log line 45", log_text)
            self.assertIn("status=OK", log_text)
            self.assertLessEqual(len(tail_lines(log_text, 40)), 40)
            self.assertNotIn("<score-partwise", log_text)

    def test_explicit_chinese_filename_and_both_formats(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 路径 测试 ") as td:
            base = Path(td)
            project_root = base / "root"
            project_root.mkdir()
            sample = base / "样张 钢琴.pdf"
            sample.write_bytes(b"%PDF-1.4\n% fake pdf for path tests\n%%EOF\n")
            out_file = base / "输出 结果.mxl"

            result = convert_pdf(
                sample,
                engine=FakeEngine(GOOD_XML),
                output=out_file,
                output_format="both",
                root=project_root,
            )

            self.assertEqual(
                [path.name for path in result.outputs],
                ["输出 结果.mxl", "输出 结果.musicxml"],
            )
            for path in result.outputs:
                self.assertTrue(path.is_file())
                self.assertEqual(verify_file(path), GOOD_EXPECTED)
            with zipfile.ZipFile(result.outputs[0], "r") as zf:
                self.assertEqual(zf.namelist(), ["META-INF/container.xml", "score.musicxml"])
            raw_xml = result.outputs[1].read_bytes()
            self.assertFalse(raw_xml.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"score-partwise", raw_xml[:200])

    def test_homr_stub_returns_structured_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score 路径 测试 ") as td:
            base = Path(td)
            project_root = base / "root"
            project_root.mkdir()
            sample = base / "样张.pdf"
            sample.write_bytes(b"%PDF-1.4\n%%EOF\n")
            with self.assertRaises(EngineError) as ctx:
                convert_pdf(
                    sample,
                    engine=HomrEngine(),
                    output=base / "out",
                    root=project_root,
                )
            self.assertEqual(ctx.exception.code, "ENGINE_NOT_INSTALLED")
            log_path = project_root / "logs" / "last_run.log"
            self.assertTrue(log_path.is_file())
            self.assertIn("ENGINE_NOT_INSTALLED", read_text(log_path))


if __name__ == "__main__":
    unittest.main()
