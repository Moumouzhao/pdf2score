from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from unittest import mock  # noqa: E402

from pdf2score import catalog  # noqa: E402
from pdf2score.pipeline import convert_pdf  # noqa: E402
from pdf2score.web import create_app  # noqa: E402
from tests.test_pipeline import GOOD_XML, FakeEngine  # noqa: E402
from tests.test_verify import GOOD_EXPECTED  # noqa: E402

PDF_BYTES = b"%PDF-1.4\n% fake pdf for web tests\n%%EOF\n"


def fake_convert(pdf_path: Path, **kwargs: Any):
    return convert_pdf(
        pdf_path,
        engine=FakeEngine(GOOD_XML),
        output=kwargs["output"],
        output_format=kwargs.get("output_format", "mxl"),
        root=kwargs["root"],
        timeout_seconds=kwargs.get("timeout_seconds", 60),
    )


def wait_job(client: TestClient, job_id: str, timeout: float = 8.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] in ("succeeded", "failed"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"job did not finish in time: {last}")


class WebTests(unittest.TestCase):
    def test_index_engines_and_historical_history(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            root = Path(td) / "root"
            out = root / "output"
            out.mkdir(parents=True)
            (out / "score-86475122.mxl").write_bytes(b"PK\x03\x04hist")
            app = create_app(root=root, convert_fn=fake_convert)
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                page = client.get("/")
                self.assertEqual(page.status_code, 200)
                self.assertIn("拾谱", page.text)
                self.assertIn("ScoreLoom", page.text)
                self.assertIn("曲名 ↔ 产物对照清单", page.text)

                engines = client.get("/api/engines").json()
                names = {e["name"]: e for e in engines["engines"]}
                self.assertIn("audiveris", names)
                self.assertIn("homr", names)
                self.assertFalse(names["homr"]["available"])
                self.assertEqual(engines["defaultEngine"], "audiveris")

                hist = client.get("/api/history").json()
                self.assertEqual(hist["count"], 1)
                entry = hist["entries"][0]
                self.assertEqual(entry["outputFile"], "score-86475122.mxl")
                self.assertTrue(entry["historical"])
                self.assertEqual(entry["originalName"], "")
                self.assertTrue(entry["exists"])
                self.assertTrue(entry["downloadUrl"].startswith("/api/artifacts/download?file="))
                self.assertTrue((out / "score-86475122.mxl").is_file())

    def test_upload_rejects_non_pdf_and_bad_header(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = create_app(root=root, convert_fn=fake_convert)
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                r1 = client.post(
                    "/api/convert",
                    files={"file": ("notes.txt", b"hello", "text/plain")},
                    data={"engine": "audiveris"},
                )
                self.assertEqual(r1.status_code, 400)
                self.assertEqual(r1.json()["detail"]["code"], "INVALID_PDF")

                r2 = client.post(
                    "/api/convert",
                    files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
                    data={"engine": "audiveris"},
                )
                self.assertEqual(r2.status_code, 400)
                self.assertEqual(r2.json()["detail"]["code"], "INVALID_PDF")

                r3 = client.post(
                    "/api/convert",
                    files={"file": ("ok.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "unknown-engine"},
                )
                self.assertEqual(r3.status_code, 400)
                self.assertEqual(r3.json()["detail"]["code"], "UNKNOWN_ENGINE")

    def test_convert_job_history_rename_download_and_delete(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = create_app(root=root, convert_fn=fake_convert)
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                resp = client.post(
                    "/api/convert",
                    files={"file": ("大鱼海棠 测试 样张.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "audiveris"},
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                job_id = resp.json()["jobId"]
                job = wait_job(client, job_id)
                self.assertEqual(job["status"], "succeeded", job)
                self.assertEqual(job["summary"], GOOD_EXPECTED)
                self.assertEqual(job["engineVersion"], "0.0-test")
                self.assertTrue(job["logTail"])
                self.assertLessEqual(len(job["logTail"]), 40)
                self.assertNotIn("<score-partwise", "\n".join(job["logTail"]))
                self.assertEqual(len(job["outputs"]), 1)
                output_file = job["outputFile"]
                self.assertEqual(output_file, "大鱼海棠 测试 样张.mxl")

                hist = client.get("/api/history").json()
                self.assertEqual(hist["count"], 1)
                entry = hist["entries"][0]
                self.assertEqual(entry["originalName"], "大鱼海棠 测试 样张.pdf")
                self.assertEqual(entry["displayTitle"], "大鱼海棠 测试 样张")
                self.assertEqual(entry["summary"], GOOD_EXPECTED)
                self.assertEqual(entry["outputFile"], output_file)
                self.assertTrue(entry["exists"])
                self.assertFalse(entry["historical"])

                index_bytes = (root / "output" / "index.json").read_bytes()
                self.assertFalse(index_bytes.startswith(b"\xef\xbb\xbf"))
                self.assertIn("大鱼海棠 测试 样张.pdf".encode("utf-8"), index_bytes)

                dl = client.get(entry["downloadUrl"])
                self.assertEqual(dl.status_code, 200)
                self.assertTrue(dl.content.startswith(b"PK"))
                from urllib.parse import unquote

                self.assertIn(
                    output_file, unquote(dl.headers.get("content-disposition", ""))
                )

                renamed = client.post(
                    "/api/history/rename",
                    json={"outputFile": output_file, "displayTitle": "大鱼海棠 · 指法版"},
                )
                self.assertEqual(renamed.status_code, 200, renamed.text)
                self.assertEqual(renamed.json()["entry"]["displayTitle"], "大鱼海棠 · 指法版")
                self.assertEqual(
                    catalog.list_entries(root / "output")[0]["displayTitle"], "大鱼海棠 · 指法版"
                )

                kept = client.post(
                    "/api/history/delete",
                    json={"outputFile": output_file, "deleteFile": False},
                )
                self.assertEqual(kept.status_code, 200)
                self.assertFalse(kept.json()["fileDeleted"])
                self.assertTrue((root / "output" / output_file).is_file())
                self.assertEqual(client.get("/api/history").json()["count"], 0)

                # re-convert then delete both record and file
                resp2 = client.post(
                    "/api/convert",
                    files={"file": ("第二份.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "audiveris"},
                )
                job2 = wait_job(client, resp2.json()["jobId"])
                self.assertEqual(job2["status"], "succeeded")
                file2 = job2["outputFile"]
                removed = client.post(
                    "/api/history/delete",
                    json={"outputFile": file2, "deleteFile": True},
                )
                self.assertEqual(removed.status_code, 200)
                self.assertTrue(removed.json()["fileDeleted"])
                self.assertFalse((root / "output" / file2).exists())

    def test_path_traversal_blocked_on_all_artifact_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            base = Path(td)
            root = base / "root"
            out = root / "output"
            out.mkdir(parents=True)
            secret = base / "secret.mxl"
            secret.write_bytes(b"PK\x03\x04secret")
            (out / "normal.mxl").write_bytes(b"PK\x03\x04normal")
            app = create_app(root=root, convert_fn=fake_convert)
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                for bad in ("../secret.mxl", "..\\secret.mxl", str(secret), "sub/../../secret.mxl"):
                    dl = client.get("/api/artifacts/download", params={"file": bad})
                    self.assertEqual(dl.status_code, 400, bad)
                    rn = client.post(
                        "/api/history/rename",
                        json={"outputFile": bad, "displayTitle": "x"},
                    )
                    self.assertEqual(rn.status_code, 400, bad)
                    rm = client.post(
                        "/api/history/delete",
                        json={"outputFile": bad, "deleteFile": True},
                    )
                    self.assertEqual(rm.status_code, 400, bad)

                for bad in ("notes.txt", "index.json", "missing.mxl", ""):
                    dl = client.get("/api/artifacts/download", params={"file": bad})
                    self.assertIn(dl.status_code, (400, 404), bad)

                missing = client.post(
                    "/api/history/reveal", json={"outputFile": "../secret.mxl"}
                )
                self.assertEqual(missing.status_code, 400)
                self.assertTrue(secret.is_file())
                self.assertTrue((out / "normal.mxl").is_file())

    def test_homr_job_fails_with_structured_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = create_app(root=root)  # real pipeline, homr mocked as uninstalled
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                resp = client.post(
                    "/api/convert",
                    files={"file": ("样张.pdf", PDF_BYTES, "application/pdf")},
                    data={"engine": "homr"},
                )
                self.assertEqual(resp.status_code, 200)
                job = wait_job(client, resp.json()["jobId"])
                self.assertEqual(job["status"], "failed")
                self.assertEqual(job["error"]["code"], "ENGINE_NOT_INSTALLED")
                self.assertTrue(job["logTail"])
                self.assertIn("ENGINE_NOT_INSTALLED", "\n".join(job["logTail"]))
                self.assertEqual(client.get("/api/history").json()["count"], 0)

    def test_unknown_job_404(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score web ") as td:
            root = Path(td) / "root"
            root.mkdir()
            app = create_app(root=root, convert_fn=fake_convert)
            with mock.patch(
                "pdf2score.engines.registry.resolve_homr_executable",
                return_value=(None, "missing"),
            ), TestClient(app) as client:
                r = client.get("/api/jobs/does-not-exist")
                self.assertEqual(r.status_code, 404)
                self.assertEqual(r.json()["detail"]["code"], "JOB_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
