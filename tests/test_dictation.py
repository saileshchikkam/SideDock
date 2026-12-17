"""No live microphone is used by automated tests."""
import base64
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QProcess
from sidedock.composer import NoteComposer
from sidedock.dictation import LocalDictation, parse_message, speech_command


class DictationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_protocol_treats_recognized_unicode_as_plain_text(self):
        payload = "Review café — सुधार"
        encoded = base64.b64encode(payload.encode("utf-8"))
        self.assertEqual(parse_message(b"TEXT:" + encoded), ("text", payload))
        self.assertEqual(parse_message(b"READY:en-US"), ("ready", "en-US"))
        self.assertEqual(parse_message(b"ERROR:no-recognizer"), ("error", "no-recognizer"))
        self.assertIsNone(parse_message(b"TEXT:%%%"))
        self.assertIsNone(parse_message(b"unknown"))

    def test_helper_is_fixed_local_recognizer_no_cloud_fallback(self):
        program, args = speech_command()
        script = base64.b64decode(args[-1]).decode("utf-16-le")
        self.assertTrue(program.lower().endswith("powershell.exe"))
        self.assertIn("InstalledRecognizers()", script)
        self.assertIn("SetInputToDefaultAudioDevice()", script)
        self.assertIn("DictationGrammar", script)
        self.assertNotIn("http", script)
        self.assertNotIn("ExecutionPolicy", args)

    def test_stop_suppresses_late_phrases_and_resets_active_state(self):
        controller = LocalDictation()
        controller.active = True
        controller.buffer = b"unfinished"
        controller.timeout.start(1000)
        events = []
        controller.active_changed.connect(events.append)
        controller.stop()
        self.assertFalse(controller.active)
        self.assertFalse(controller.timeout.isActive())
        self.assertEqual(controller.buffer, b"")
        self.assertEqual(events, [False])
        self.assertEqual(controller.process.state(), QProcess.NotRunning)

    def test_composer_inserts_phrases_and_save_stops_microphone(self):
        saved = []
        composer = NoteComposer(lambda text, source: saved.append((text, source)), lambda: None)
        self.addCleanup(composer.close)
        composer.set_content("First point", editing=True)
        composer.show()
        composer.dictation.active = True
        composer.insert_phrase("Second point")
        self.assertEqual(composer.editor.toPlainText(), "First point Second point")
        self.assertEqual(composer.save_button.text(), "Save Changes")
        composer.save_button.click()
        self.assertFalse(composer.dictation.active)
        composer.insert_phrase("late phrase")
        self.assertEqual(saved, [("First point Second point", "note")])
        self.assertEqual(composer.editor.toPlainText(), "First point Second point")
        composer.set_content("OCR", "ocr")
        self.assertTrue(composer.mic_button.isHidden())

    def test_missing_engine_error_is_visible(self):
        composer = NoteComposer(lambda *_: None, lambda: None)
        self.addCleanup(composer.close)
        composer.show()
        composer.dictation.status.emit("No compatible local desktop speech recognizer installed.")
        self.assertIn("No compatible", composer.mic_status.text())
        self.assertFalse(composer.dictation.active)


if __name__ == "__main__":
    unittest.main()
