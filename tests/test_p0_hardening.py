from __future__ import annotations

import inspect
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from pdf2score import catalog, cli, desktop, paths, web  # noqa: E402
from pdf2score.engines.audiveris import AudiverisEngine, clear_probe_cache  # noqa: E402
from tests.test_pipeline import GOOD_XML  # noqa: E402


class AudiverisHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_probe_cache()

    def tearDown(self) -> None:
        clear_probe_cache()

    def test_probe_cache_force_and_clear(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score aud ") as td:
            exe = Path(td) / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            engine = AudiverisEngine(executable=exe)
            completed = SimpleNamespace(
                returncode=0,
                stdout="Version: 5.11.0\nJava VM: OpenJDK 25\n",
                stderr="",
            )
            with mock.patch(
                "pdf2score.engines.audiveris.subprocess.run", return_value=completed
            ) as run_mock:
                s1 = engine.probe()
                s1.details["mutated"] = True
                s2 = engine.probe()
                self.assertEqual(run_mock.call_count, 1)
                self.assertTrue(s2.available)
                self.assertEqual(s2.version, "5.11.0")
                self.assertNotIn("mutated", s2.details)

                if os.name == "nt":
                    expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    if expected_flag:
                        self.assertEqual(
                            run_mock.call_args.kwargs.get("creationflags"),
                            expected_flag,
                        )

                engine.probe(force=True)
                self.assertEqual(run_mock.call_count, 2)

                clear_probe_cache()
                engine.probe()
                self.assertEqual(run_mock.call_count, 3)

    def test_convert_uses_no_window_and_skips_redundant_probe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score aud ") as td:
            base = Path(td)
            exe = base / "Audiveris.exe"
            exe.write_bytes(b"MZ fake")
            pdf = base / "input.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            job_dir = base / "job"
            job_dir.mkdir()
            engine = AudiverisEngine(executable=exe)

            captured: dict = {}

            class FakeProc:
                def __init__(self, cmd, **kwargs):
                    captured["cmd"] = cmd
                    captured["kwargs"] = kwargs
                    self.pid = 12345
                    self.returncode = 0
                    out_dir = job_dir / "audiveris_out"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "input.musicxml").write_bytes(GOOD_XML)
                    import io

                    self.stdout = io.StringIO("Version: 5.11.0\nexport done\n")

                def poll(self):
                    return self.returncode

                def wait(self, timeout=None):
                    return self.returncode

            with mock.patch(
                "pdf2score.engines.audiveris.subprocess.Popen", side_effect=FakeProc
            ) as popen_mock, mock.patch.object(
                engine, "probe", side_effect=AssertionError("probe should not run")
            ):
                result = engine.convert(pdf, job_dir)

            self.assertEqual(result.version, "5.11.0")
            self.assertEqual(popen_mock.call_count, 1)
            if os.name == "nt":
                expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if expected_flag:
                    self.assertEqual(
                        captured["kwargs"].get("creationflags"),
                        expected_flag,
                    )


class CliDataDirTests(unittest.TestCase):
    def test_cmd_convert_honors_data_dir_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score cli ") as td:
            data = Path(td) / "isolated"
            pdf = Path(td) / "demo.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            args = SimpleNamespace(
                pdf=str(pdf),
                engine="homr",
                out=None,
                format="mxl",
                conflict="overwrite",
                timeout=None,
            )
            with mock.patch.dict(
                os.environ, {paths.DATA_DIR_ENV: str(data)}, clear=False
            ), mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), mock.patch("builtins.print"):
                rc = cli._cmd_convert(args)
            self.assertEqual(rc, 3)
            log_path = data / "logs" / "last_run.log"
            self.assertTrue(log_path.is_file())
            self.assertIn("ENGINE_NOT_INSTALLED", log_path.read_text(encoding="utf-8"))


class WebHardeningTests(unittest.TestCase):
    def test_no_import_time_global_app(self) -> None:
        self.assertFalse(hasattr(web, "app"))

    def test_health_and_local_only_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score sec ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = web.create_app(root=root, convert_fn=lambda *a, **k: None)
            with TestClient(app) as client:
                with mock.patch.object(
                    web, "engine_statuses", side_effect=AssertionError("must not probe")
                ):
                    health = client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json(), {"ok": True})

                bad_host = client.get("/api/health", headers={"host": "evil.example:8765"})
                self.assertEqual(bad_host.status_code, 403)
                self.assertEqual(bad_host.json()["detail"]["code"], "FORBIDDEN_HOST")

                for origin in ("https://evil.example", "null"):
                    resp = client.post(
                        "/api/history/reveal",
                        json={"outputFile": None},
                        headers={"origin": origin},
                    )
                    self.assertEqual(resp.status_code, 403, origin)
                    self.assertEqual(resp.json()["detail"]["code"], "FORBIDDEN_ORIGIN")

                cross_site = client.post(
                    "/api/history/reveal",
                    json={"outputFile": None},
                    headers={"sec-fetch-site": "cross-site"},
                )
                self.assertEqual(cross_site.status_code, 403)
                self.assertEqual(cross_site.json()["detail"]["code"], "FORBIDDEN_ORIGIN")

                allowed = client.post(
                    "/api/settings/audiveris",
                    json={"path": ""},
                    headers={
                        "host": "127.0.0.1:8765",
                        "origin": "http://127.0.0.1:8765",
                        "sec-fetch-site": "same-origin",
                    },
                )
                self.assertEqual(allowed.status_code, 400)
                self.assertEqual(
                    allowed.json()["detail"]["code"], "INVALID_AUDIVERIS_PATH"
                )

    def test_settings_reports_audiveris_available_flag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score set ") as td:
            root = Path(td) / "root"
            root.mkdir()
            fake_exe = root / "not_audiveris.exe"
            fake_exe.write_bytes(b"MZ fake")
            app = web.create_app(root=root, convert_fn=lambda *a, **k: None)
            with TestClient(app) as client:
                with mock.patch(
                    "pdf2score.engines.audiveris.subprocess.run",
                    return_value=SimpleNamespace(returncode=1, stdout="", stderr="nope"),
                ):
                    resp = client.post(
                        "/api/settings/audiveris", json={"path": str(fake_exe)}
                    )
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertIn("audiverisAvailable", body)
                self.assertFalse(body["audiverisAvailable"])
                page = client.get("/").text
                self.assertIn("/static/app.css", page)
                self.assertIn("/static/app.js", page)
                js = client.get("/static/app.js").text
                self.assertIn("路径已保存，但 Audiveris 检测未通过", js)


class CatalogConcurrencyTests(unittest.TestCase):
    def test_concurrent_register_and_rename_keep_all_entries(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score conc ") as td:
            out = Path(td) / "output"
            out.mkdir()
            total = 20
            files = []
            for idx in range(total):
                p = out / f"score-{idx:02d}.mxl"
                p.write_bytes(b"PK\x03\x04data")
                files.append(p)

            errors: list[Exception] = []

            def worker(path: Path, idx: int) -> None:
                try:
                    catalog.register_conversion(
                        out,
                        path,
                        original_name=f"曲目 {idx}.pdf",
                        engine="audiveris",
                        summary={"warnings": []},
                    )
                    catalog.update_display_title(out, path.name, f"显示名 {idx}")
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=(path, idx))
                for idx, path in enumerate(files)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            entries = catalog.list_entries(out)
            self.assertEqual(len(entries), total)
            titles = {entry["outputFile"]: entry["displayTitle"] for entry in entries}
            for idx in range(total):
                self.assertEqual(titles[f"score-{idx:02d}.mxl"], f"显示名 {idx}")


class DesktopHardeningTests(unittest.TestCase):
    def test_wait_ready_polls_health_endpoint(self) -> None:
        src = inspect.getsource(desktop._wait_ready)
        self.assertIn("/api/health", src)
        self.assertNotIn("/api/engines", src)

    def test_single_instance_mutex_per_data_dir(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows named mutex test")
        with tempfile.TemporaryDirectory(prefix="pdf2score mtx ") as td:
            d1 = Path(td) / "data1"
            d2 = Path(td) / "data2"
            h1, dup1 = desktop._acquire_single_instance(d1)
            h_same = None
            h2 = None
            try:
                self.assertFalse(dup1)
                self.assertIsNotNone(h1)

                h_same, dup_same = desktop._acquire_single_instance(d1)
                self.assertTrue(dup_same)
                self.assertIsNone(h_same)

                h2, dup2 = desktop._acquire_single_instance(d2)
                self.assertFalse(dup2)
                self.assertIsNotNone(h2)
            finally:
                desktop._release_single_instance(h_same)
                desktop._release_single_instance(h2)
                desktop._release_single_instance(h1)

            h_after, dup_after = desktop._acquire_single_instance(d1)
            try:
                self.assertFalse(dup_after)
                self.assertIsNotNone(h_after)
            finally:
                desktop._release_single_instance(h_after)


if __name__ == "__main__":
    unittest.main()
