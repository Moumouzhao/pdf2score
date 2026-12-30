from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from pdf2score import paths  # noqa: E402
from pdf2score.config import (  # noqa: E402
    AppConfig,
    load_settings,
    resolve_audiveris_executable,
    save_settings,
)
from pdf2score.web import create_app  # noqa: E402


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop(paths.DATA_DIR_ENV, None)
    env.pop("PDF2SCORE_AUDIVERIS", None)
    env.pop("PDF2SCORE_CONFIG", None)
    if extra:
        env.update(extra)
    return env


class PathsModeTests(unittest.TestCase):
    def test_dev_mode_uses_repo_root(self) -> None:
        with mock.patch.dict(os.environ, _clean_env(), clear=True), mock.patch.object(
            paths, "is_frozen", return_value=False
        ):
            self.assertEqual(paths.data_dir(), paths.REPO_ROOT)
            self.assertEqual(paths.output_dir(), paths.REPO_ROOT / "output")
            self.assertEqual(paths.work_dir(), paths.REPO_ROOT / "work")
            self.assertEqual(paths.logs_dir(), paths.REPO_ROOT / "logs")
            self.assertEqual(paths.config_dir(), paths.REPO_ROOT / "config")
            self.assertEqual(paths.settings_path(), paths.REPO_ROOT / "config" / "settings.json")
            self.assertEqual(paths.resource_dir(), paths.REPO_ROOT)
            self.assertEqual(paths.static_dir(), paths.REPO_ROOT / "src" / "pdf2score" / "static")
            self.assertTrue((paths.static_dir() / "index.html").is_file())
            self.assertEqual(
                paths.default_config_path(), paths.REPO_ROOT / "config" / "engines.toml"
            )

    def test_env_data_dir_override_wins(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score data ") as td:
            custom = Path(td) / "我的 数据"
            with mock.patch.dict(
                os.environ, _clean_env({paths.DATA_DIR_ENV: str(custom)}), clear=True
            ), mock.patch.object(paths, "is_frozen", return_value=True):
                self.assertEqual(paths.data_dir(), custom)
                self.assertEqual(paths.output_dir(), custom / "output")
                self.assertEqual(paths.work_dir(), custom / "work")
                self.assertEqual(paths.logs_dir(), custom / "logs")
                self.assertEqual(paths.config_dir(), custom / "config")
                self.assertEqual(paths.desktop_log(), custom / "logs" / "desktop.log")
                paths.ensure_data_dirs()
                for sub in ("output", "work", "logs", "config"):
                    self.assertTrue((custom / sub).is_dir(), sub)

    def test_frozen_mode_uses_localappdata_and_meipass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score frozen ") as td:
            base = Path(td)
            meipass = base / "_internal"
            meipass.mkdir()
            local = base / "LocalAppData"
            local.mkdir()
            env = _clean_env({"LOCALAPPDATA": str(local)})
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                paths, "is_frozen", return_value=True
            ), mock.patch.object(sys, "_MEIPASS", str(meipass), create=True):
                self.assertEqual(paths.resource_dir(), meipass)
                self.assertEqual(
                    paths.static_dir(), meipass / "pdf2score" / "static"
                )
                self.assertEqual(
                    paths.default_config_path(), meipass / "config" / "engines.toml"
                )
                expected_data = local / "pdf2score"
                self.assertEqual(paths.data_dir(), expected_data)
                self.assertEqual(paths.output_dir(), expected_data / "output")
                self.assertEqual(paths.work_dir(), expected_data / "work")
                self.assertEqual(paths.logs_dir(), expected_data / "logs")
                self.assertEqual(paths.config_dir(), expected_data / "config")
                self.assertEqual(paths.settings_path(), expected_data / "config" / "settings.json")
                self.assertEqual(paths.last_run_log(), expected_data / "logs" / "last_run.log")
                paths.ensure_data_dirs()
                for sub in ("output", "work", "logs", "config"):
                    self.assertTrue((expected_data / sub).is_dir(), sub)

    def test_frozen_mode_falls_back_to_home_appdata(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score frozen2 ") as td:
            env = _clean_env()
            env.pop("LOCALAPPDATA", None)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                paths, "is_frozen", return_value=True
            ), mock.patch.object(Path, "home", return_value=Path(td)):
                self.assertEqual(paths.data_dir(), Path(td) / "AppData" / "Local" / "pdf2score")


class AudiverisResolutionTests(unittest.TestCase):
    def _touch(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ fake exe")
        return path

    def test_priority_settings_then_config_then_path_then_standard_then_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score res ") as td:
            base = Path(td)
            data = base / "data"
            settings_exe = self._touch(base / "user" / "Audiveris.exe")
            config_exe = self._touch(base / "cfg" / "Audiveris.exe")
            path_exe = self._touch(base / "pathdir" / "Audiveris.exe")
            std_exe = self._touch(base / "std" / "Audiveris.exe")
            cfg = AppConfig(audiveris_executable=str(config_exe))
            env = _clean_env()

            save_settings({"audiveris_path": str(settings_exe)}, data)
            found, source = resolve_audiveris_executable(
                cfg,
                data_dir=data,
                env=env,
                which=lambda name: str(path_exe),
                standard_candidates=[std_exe],
            )
            self.assertEqual((found, source), (settings_exe.resolve(), "settings"))

            # settings path missing -> falls back to config (not PATH)
            save_settings({"audiveris_path": str(base / "nope" / "Audiveris.exe")}, data)
            found, source = resolve_audiveris_executable(
                cfg,
                data_dir=data,
                env=env,
                which=lambda name: str(path_exe),
                standard_candidates=[std_exe],
            )
            self.assertEqual((found, source), (config_exe.resolve(), "config"))

            # config path missing -> PATH
            cfg_bad = AppConfig(audiveris_executable=str(base / "missing" / "Audiveris.exe"))
            found, source = resolve_audiveris_executable(
                cfg_bad,
                data_dir=data,
                env=env,
                which=lambda name: str(path_exe) if name == "Audiveris.exe" else None,
                standard_candidates=[std_exe],
            )
            self.assertEqual((found, source), (path_exe.resolve(), "PATH"))

            # PATH empty -> standard directories
            found, source = resolve_audiveris_executable(
                cfg_bad,
                data_dir=data,
                env=env,
                which=lambda name: None,
                standard_candidates=[base / "nope.exe", std_exe],
            )
            self.assertEqual((found, source), (std_exe.resolve(), "standard"))

            # everything missing -> (None, "missing") without raising
            found, source = resolve_audiveris_executable(
                cfg_bad,
                data_dir=data,
                env=env,
                which=lambda name: None,
                standard_candidates=[],
            )
            self.assertIsNone(found)
            self.assertEqual(source, "missing")

    def test_env_override_used_only_when_file_exists(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score res ") as td:
            base = Path(td)
            data = base / "data"
            env_exe = self._touch(base / "env" / "Audiveris.exe")
            cfg = AppConfig(audiveris_executable=str(base / "missing.exe"))
            env = _clean_env({"PDF2SCORE_AUDIVERIS": str(env_exe)})
            found, source = resolve_audiveris_executable(
                cfg, data_dir=data, env=env, which=lambda n: None, standard_candidates=[]
            )
            self.assertEqual((found, source), (env_exe.resolve(), "env"))
            env["PDF2SCORE_AUDIVERIS"] = str(base / "gone.exe")
            found, source = resolve_audiveris_executable(
                cfg, data_dir=data, env=env, which=lambda n: None, standard_candidates=[]
            )
            self.assertEqual((found, source), (None, "missing"))

    def test_settings_roundtrip_utf8_atomic(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf2score set ") as td:
            data = Path(td)
            save_settings({"audiveris_path": r"C:\工具\Audiveris.exe"}, data)
            self.assertEqual(
                load_settings(data)["audiveris_path"], r"C:\工具\Audiveris.exe"
            )
            raw = (data / "config" / "settings.json").read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(list((data / "config").glob("*.tmp-*")), [])


class WebSettingsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pdf2score settings ")
        self.root = Path(self._td.name) / "root"
        self.root.mkdir()
        self.app = create_app(root=self.root, convert_fn=lambda *a, **k: None)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._td.cleanup()

    def test_get_settings_reports_data_dirs(self) -> None:
        resp = self.client.get("/api/settings")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["dataDir"], str(self.root.resolve()))
        self.assertEqual(data["outputDir"], str((self.root / "output").resolve()))
        self.assertTrue((self.root / "config").is_dir())
        self.assertTrue((self.root / "output").is_dir())
        self.assertTrue((self.root / "work").is_dir())
        self.assertTrue((self.root / "logs").is_dir())

    def test_invalid_audiveris_paths_rejected(self) -> None:
        bad_paths = [
            "",
            "   ",
            str(self.root / "missing" / "Audiveris.exe"),
            str(self.root / "not_an_exe.txt"),
        ]
        not_exe = self.root / "Audiveris.bin"
        not_exe.write_bytes(b"data")
        bad_paths.append(str(not_exe))
        for bad in bad_paths:
            resp = self.client.post("/api/settings/audiveris", json={"path": bad})
            self.assertEqual(resp.status_code, 400, bad)
            self.assertEqual(resp.json()["detail"]["code"], "INVALID_AUDIVERIS_PATH")
        self.assertFalse((self.root / "config" / "settings.json").exists())

    def test_valid_audiveris_path_persisted_and_reprobed(self) -> None:
        exe = self.root / "tools" / "Audiveris.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ fake")
        resp = self.client.post("/api/settings/audiveris", json={"path": str(exe)})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["settings"]["audiverisPath"], str(exe.resolve()))
        self.assertEqual(data["settings"]["audiverisSource"], "settings")
        self.assertEqual(data["settings"]["audiverisSaved"], str(exe.resolve()))
        self.assertTrue(any(e["name"] == "audiveris" for e in data["engines"]))

        settings_file = self.root / "config" / "settings.json"
        self.assertTrue(settings_file.is_file())
        raw = settings_file.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(
            json.loads(raw.decode("utf-8"))["audiveris_path"], str(exe.resolve())
        )
        again = self.client.get("/api/settings").json()
        self.assertEqual(again["audiverisSource"], "settings")
        self.assertEqual(again["audiverisPath"], str(exe.resolve()))

    def test_missing_executable_endpoint_shape(self) -> None:
        # /api/engines always returns structured statuses, even without Audiveris
        resp = self.client.get("/api/engines")
        self.assertEqual(resp.status_code, 200)
        engines = {e["name"]: e for e in resp.json()["engines"]}
        self.assertIn("resolvedPath", engines["audiveris"])
        self.assertIn("source", engines["audiveris"])
        self.assertFalse(engines["homr"]["available"])

    def test_settings_index_page_contains_new_controls(self) -> None:
        page = self.client.get("/").text
        self.assertIn("audiverisBox", page)
        self.assertIn("dataDirText", page)
        self.assertIn("保存并检测", page)


if __name__ == "__main__":
    unittest.main()
