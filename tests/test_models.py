"""The Whisper model: finding its folder, loading it at startup, old configs."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import device_config
import main
import transcriber
from tests.test_app_flow import FakeRecorder, FakeUI


class ModelTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.patch("device_config.CONFIG_PATH", self.root / "config.json")
        self.patch("transcriber.MODEL_ROOTS", [self.root / "a", self.root / "b"])

    def patch(self, target, value):
        patcher = mock.patch(target, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, *folders):
        for folder in folders:
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / "model.bin").touch()


class FindModelTest(ModelTestCase):
    def found(self):
        return transcriber.Transcriber.find_model_dir().relative_to(self.root).as_posix()

    def test_exact_folder_wins(self):
        self.install("a/faster-whisper-large-v3-turbo", "a/model-large-v3-turbo")
        self.assertEqual(self.found(), "a/model-large-v3-turbo")

    def test_renamed_folder(self):
        self.install("b/faster-whisper-large-v3-turbo")
        self.assertEqual(self.found(), "b/faster-whisper-large-v3-turbo")

    def test_empty_folder_is_skipped(self):
        (self.root / "a/model-large-v3-turbo").mkdir(parents=True)
        self.install("b/model-large-v3-turbo")
        self.assertEqual(self.found(), "b/model-large-v3-turbo")

    def test_other_models_are_never_used(self):
        self.install("a/model-medium", "a/model-small", "a/model")
        with self.assertRaises(FileNotFoundError):
            self.found()


class StartTest(ModelTestCase):
    """The app with a fake model that only remembers its folder and device."""

    def start_app(self, broken_devices=()):
        self.loaded = loaded = []

        class Whisper:
            def __init__(self, path, device, **_kwargs):
                if device in broken_devices:
                    raise RuntimeError("broken")
                loaded.append((Path(path).name, device))

            def transcribe(self, *_args, **_kwargs):
                return iter([]), None

        for target, value in (
            ("main.OverlayUI", FakeUI), ("main.AudioRecorder", FakeRecorder),
            ("main.HotkeyManager", mock.Mock()), ("transcriber.WhisperModel", Whisper),
            ("main.MODEL_INFO_SEC", 0),
            ("transcriber.Transcriber._resolve_device", lambda _self: ("cuda", "int8")),
        ):
            self.patch(target, value)
        self.app = main.SilicantApp()
        self.addCleanup(self.app._loop.close)
        self.addCleanup(self.app.injector.shutdown)
        self.app._loop.run_until_complete(self.app._load_model_async())

    def test_start_on_gpu(self):
        self.install("a/model-medium", "a/model-large-v3-turbo")
        self.start_app()
        self.assertEqual(self.loaded, [("model-large-v3-turbo", "cuda")])
        self.assertEqual(self.app.ui.notification, "Large Turbo-Modell auf GPU geladen")

    def test_start_with_broken_gpu(self):
        self.install("a/model-large-v3-turbo")
        self.start_app(broken_devices=("cuda",))
        self.assertEqual(self.loaded, [("model-large-v3-turbo", "cpu")])
        self.assertEqual(self.app.ui.notification, "Large Turbo-Modell auf CPU geladen")

    def test_start_without_model(self):
        self.install("a/model-medium")
        self.start_app()
        self.assertEqual(self.loaded, [])
        self.assertIn("Modell fehlt", self.app.ui.notification)

    def test_config_of_an_older_version(self):
        """Still contains the model selection: ignored, the language stays."""
        device_config.CONFIG_PATH.write_text(json.dumps({
            "benchmark_completed": True, "selected_model": "medium", "selected_language": "en",
        }), encoding="utf-8")
        self.install("a/model-medium", "a/model-large-v3-turbo")
        self.start_app()
        self.assertEqual(self.loaded, [("model-large-v3-turbo", "cuda")])
        self.assertEqual(self.app.transcriber.language, "en")


if __name__ == "__main__":
    unittest.main()
