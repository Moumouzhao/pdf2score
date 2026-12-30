from __future__ import annotations

import io
import queue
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

from pdf2score import desktop, paths, web  # noqa: E402
from pdf2score.engines.audiveris import AudiverisEngine, _AudiverisProgressParser  # noqa: E402
from pdf2score.engines.base import EngineError  # noqa: E402
from pdf2score.models import EngineOptions  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from tests.test_pipeline import GOOD_XML, FakeEngine  # noqa: E402

PDF_BYTES = b"%PDF-1.4\n% fake pdf for p1 tests\n%%EOF\n"


class _BlockingSlowProc:
    def __init__(self, cmd, **kwargs) -> None:
        self.pid = 99999
        self.returncode: int | None = None
        self._stop = threading.Event()
        self._buf = io.StringIO("INFO [] Main | Running in batch mode\n")
        self.stdout = self._SlowStream(self._stop, self._buf)

    class _SlowStream:
        def __init__(self, stop: threading.Event, buf: io.StringIO) -> None:
            self._stop = stop
            self._buf = buf
            self.closed = False

        def __iter__(self):
            for line in self._buf:
                yield line
            while not self._stop.is_set() and not self.closed:
                time.sleep(0.05)

        def close(self) -> None:
            self.closed = True
            self._stop.set()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15
        self._stop.set()

    def kill(self) -> None:
        self.returncode = -9
        self._stop.set()

    def wait(self, timeout: float | None = None) -> int:
        self._stop.set()
        if self.returncode is None:
            self.returncode = -15
        return self.returncode


class AudiverisStreamingTests(unittest.TestCase):
    def test_progress_parser_maps_real_log_lines_and_deduplicates(self) -> None:
        parser = _AudiverisProgressParser()
        stages = [
            parser.feed("INFO  [input] Book 560 | 2 sheets in input.pdf"),
            parser.feed("INFO  [input#1] StepMonitoring 98 | LOAD"),
            parser.feed("INFO  [input#1] StepMonitoring 98 | BINARY"),
            parser.feed("INFO  [input#1] StepMonitoring 98 | GRID"),
            parser.feed("INFO  [input#1] StepMonitoring 98 | HEADS"),
            parser.feed("INFO  [input#1] StepMonitoring 98 | RHYTHMS"),
            parser.feed("INFO  [input] PartwiseBuilder 2707 | Exporting sheet(s): [#1#2]"),
            parser.feed("INFO  [input] ScoreExporter 164 | Score input exported to out.mxl"),
        ]
        self.assertEqual(
            stages,
            [
                "已加载 PDF（共 2 页），准备识别…",
                "第 1/2 页 · 页面预处理",
                None,
                "第 1/2 页 · 识别五线谱与谱号",
                "第 1/2 页 · 识别音符与符干",
                "第 1/2 页 · 解析符号与节奏",
                "正在导出 MusicXML…",
                "引擎导出完成…",
            ],
        )

    def test_convert_streams_progress_lines_into_log(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p1 ") as td:
            base = Path(td)
            exe = base / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(PDF_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = AudiverisEngine(executable=exe)
            seen: list[str] = []

            class FakeProc:
                def __init__(self, cmd, **kwargs) -> None:
                    self.pid = 111
                    self.returncode = 0
                    out_dir = job_dir / "audiveris_out"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "input.musicxml").write_bytes(GOOD_XML)
                    self.stdout = io.StringIO(
                        "Version: 5.11.0\n"
                        "INFO [input] Book | 1 sheets in input.pdf\n"
                        "INFO [input#1] StepMonitoring 98 | LOAD\n"
                        "INFO [input#1] StepMonitoring 98 | HEADS\n"
                        "INFO [input] PartwiseBuilder 1 | Exporting sheet(s): [#1]\n"
                    )

                def poll(self) -> int:
                    return 0

            with mock.patch("pdf2score.engines.audiveris.subprocess.Popen", side_effect=FakeProc):
                res = engine.convert(
                    pdf,
                    job_dir,
                    EngineOptions(timeout_seconds=10, on_progress=seen.append),
                )

            self.assertEqual(res.version, "5.11.0")
            self.assertIn("已加载 PDF（共 1 页），准备识别…", seen)
            self.assertIn("第 1/1 页 · 识别音符与符干", seen)
            self.assertIn("正在导出 MusicXML…", seen)
            self.assertIn("StepMonitoring 98 | HEADS", res.log_path.read_text(encoding="utf-8"))

    def test_convert_cancel_terminates_process_tree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p1 ") as td:
            base = Path(td)
            exe = base / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(PDF_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = AudiverisEngine(executable=exe)
            cancel_event = threading.Event()

            def trigger() -> None:
                time.sleep(0.2)
                cancel_event.set()

            threading.Thread(target=trigger, daemon=True).start()
            with mock.patch(
                "pdf2score.engines.audiveris.subprocess.Popen", side_effect=_BlockingSlowProc
            ), mock.patch("pdf2score.engines.audiveris.terminate_process_tree") as kill_mock:
                kill_mock.side_effect = lambda p: p.terminate()
                with self.assertRaises(EngineError) as ctx:
                    engine.convert(
                        pdf,
                        job_dir,
                        EngineOptions(timeout_seconds=10, cancel_event=cancel_event),
                    )
            self.assertEqual(ctx.exception.code, "ENGINE_CANCELLED")
            self.assertEqual(kill_mock.call_count, 1)
            self.assertIn("cancelled by user", (job_dir / "engine_run.log").read_text(encoding="utf-8"))

    def test_convert_timeout_terminates_process_tree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score p1 ") as td:
            base = Path(td)
            exe = base / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(PDF_BYTES)
            job_dir = base / "job"
            job_dir.mkdir()
            engine = AudiverisEngine(executable=exe)

            with mock.patch(
                "pdf2score.engines.audiveris.subprocess.Popen", side_effect=_BlockingSlowProc
            ), mock.patch("pdf2score.engines.audiveris.terminate_process_tree") as kill_mock:
                kill_mock.side_effect = lambda p: p.terminate()
                with self.assertRaises(EngineError) as ctx:
                    engine.convert(pdf, job_dir, EngineOptions(timeout_seconds=0.25))
            self.assertEqual(ctx.exception.code, "ENGINE_TIMEOUT")
            self.assertEqual(kill_mock.call_count, 1)
            self.assertIn("timeout after", (job_dir / "engine_run.log").read_text(encoding="utf-8"))


class WorkPruningAndConflictTests(unittest.TestCase):
    def test_prune_work_dirs_only_removes_old_job_dirs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score prune ") as td:
            work = Path(td) / "work"
            work.mkdir()
            (work / ".gitkeep").write_text("", encoding="utf-8")
            (work / "web_uploads").mkdir()
            (work / "web_uploads" / "keep.pdf").write_bytes(b"keep")
            names = [
                "20261201T000001Z-aaaaaaaa",
                "20261201T000002Z-bbbbbbbb",
                "20261201T000003Z-cccccccc",
                "20261201T000004Z-dddddddd",
            ]
            for n in names:
                d = work / n
                d.mkdir()
                (d / "data.bin").write_bytes(b"x" * 100)
            removed, freed = paths.prune_work_dirs(
                work, keep=2, exclude={"20261201T000001Z-aaaaaaaa"}
            )
            self.assertEqual(removed, 1)
            self.assertGreaterEqual(freed, 100)
            self.assertFalse((work / "20261201T000002Z-bbbbbbbb").exists())
            self.assertTrue((work / "20261201T000001Z-aaaaaaaa").is_dir())
            self.assertTrue((work / "20261201T000003Z-cccccccc").is_dir())
            self.assertTrue((work / "20261201T000004Z-dddddddd").is_dir())
            self.assertTrue((work / "web_uploads" / "keep.pdf").is_file())
            self.assertTrue((work / ".gitkeep").is_file())

    def test_pipeline_conflict_rename_and_work_pruning(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score conflict ") as td:
            base = Path(td)
            root = base / "root"
            root.mkdir()
            pdf = base / "样张.pdf"
            pdf.write_bytes(PDF_BYTES)

            r1 = convert_pdf(
                pdf, engine=FakeEngine(GOOD_XML), output=root / "output", root=root, keep_work_jobs=2
            )
            r2 = convert_pdf(
                pdf,
                engine=FakeEngine(GOOD_XML),
                output=root / "output",
                root=root,
                conflict="rename",
                keep_work_jobs=2,
            )
            r3 = convert_pdf(
                pdf,
                engine=FakeEngine(GOOD_XML),
                output=root / "output",
                root=root,
                conflict="rename",
                keep_work_jobs=2,
            )
            self.assertEqual(
                [r1.outputs[0].name, r2.outputs[0].name, r3.outputs[0].name],
                ["样张.mxl", "样张 (2).mxl", "样张 (3).mxl"],
            )
            job_dirs = [p for p in (root / "work").iterdir() if p.is_dir() and p.name != "web_uploads"]
            self.assertLessEqual(len(job_dirs), 2)
            self.assertTrue(r3.work_dir.is_dir())


class WebQueueAndLifecycleTests(unittest.TestCase):
    def test_jobs_list_cancel_upload_cleanup_and_maintenance(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def controlled_convert(pdf_path: Path, **kwargs: Any):
            on_progress = kwargs.get("on_progress")
            cancel_event = kwargs.get("cancel_event")
            if on_progress:
                on_progress("第 1/1 页 · 识别音符与符干")
            started.set()
            while not release.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise EngineError("ENGINE_CANCELLED", "转换任务已取消")
                time.sleep(0.03)
            return convert_pdf(
                pdf_path,
                engine=FakeEngine(GOOD_XML),
                output=kwargs["output"],
                root=kwargs["root"],
                conflict=kwargs.get("conflict", "overwrite"),
            )

        with tempfile.TemporaryDirectory(prefix="pdf2score webq ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = web.create_app(root=root, convert_fn=controlled_convert)
            with TestClient(app) as client:
                r1 = client.post(
                    "/api/convert",
                    files={"file": ("第一份.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "audiveris", "conflict": "rename"},
                )
                r2 = client.post(
                    "/api/convert",
                    files={"file": ("第二份.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "audiveris", "conflict": "rename"},
                )
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r2.status_code, 200)
                j1, j2 = r1.json()["jobId"], r2.json()["jobId"]
                self.assertTrue(started.wait(timeout=3.0))

                listing = client.get("/api/jobs").json()
                self.assertEqual(listing["activeCount"], 1)
                self.assertEqual(listing["queuedCount"], 1)

                # Cancel queued job -> immediate cancelled status
                c2 = client.post(f"/api/jobs/{j2}/cancel")
                self.assertEqual(c2.status_code, 200)
                self.assertEqual(c2.json()["job"]["status"], "cancelled")

                # Cancel running job -> engine receives cancel_event
                c1 = client.post(f"/api/jobs/{j1}/cancel")
                self.assertEqual(c1.status_code, 200)
                deadline = time.time() + 4.0
                while time.time() < deadline:
                    snap = client.get(f"/api/jobs/{j1}").json()
                    if snap["status"] == "cancelled":
                        break
                    time.sleep(0.05)
                self.assertEqual(client.get(f"/api/jobs/{j1}").json()["status"], "cancelled")

                # Uploads dir should be completely emptied after completion/cancellation
                uploads = list((root / "work" / "web_uploads").iterdir())
                self.assertEqual(uploads, [])

                # Create stale job dir and verify maintenance cleanup removes it
                stale = root / "work" / "20261201T000001Z-deadbeef"
                stale.mkdir(parents=True)
                (stale / "tmp.bin").write_bytes(b"12345")
                clean = client.post("/api/maintenance/cleanup-work").json()
                self.assertTrue(clean["ok"])
                self.assertGreaterEqual(clean["removedDirs"], 1)
                self.assertFalse(stale.exists())

    def test_queue_full_cleans_uploaded_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score full ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = web.create_app(root=root, convert_fn=lambda *a, **k: None)
            with TestClient(app) as client:
                with mock.patch.object(
                    app.state.manager._queue, "put_nowait", side_effect=queue.Full()
                ):
                    resp = client.post(
                        "/api/convert",
                        files={"file": ("overflow.pdf", PDF_BYTES, "application/pdf")},
                        data={"engine": "audiveris"},
                    )
                self.assertEqual(resp.status_code, 429)
                self.assertEqual(resp.json()["detail"]["code"], "QUEUE_FULL")
                self.assertEqual(list((root / "work" / "web_uploads").iterdir()), [])


class DesktopLogRotationTests(unittest.TestCase):
    def test_log_stream_rotates_on_size_limit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score rot ") as td:
            log = Path(td) / "desktop.log"
            stream = desktop._LogFileStream(log, max_bytes=120)
            try:
                stream.write("A" * 80 + "\n")
                stream.write("B" * 80 + "\n")
                stream.write("C" * 20 + "\n")
            finally:
                stream.close()
            self.assertTrue(log.with_name("desktop.log.1").is_file())
            self.assertTrue(log.is_file())


if __name__ == "__main__":
    unittest.main()
