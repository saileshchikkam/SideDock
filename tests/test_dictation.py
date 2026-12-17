"""No live microphone is used by these unit tests; CI also decodes real WAV speech."""
from array import array
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QProcess
from PySide6.QtMultimedia import QAudioFormat
from sidedock.composer import NoteComposer
from sidedock.dictation import LocalDictation, Utterances, parse_message, pcm_frame


class DictationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_protocol_treats_recognized_unicode_as_plain_text(self):
        payload = "Review café — सुधार"
        encoded = payload.encode("utf-8").hex().encode("ascii")
        self.assertEqual(parse_message(b"TEXT:" + encoded), ("text", payload))
        self.assertEqual(parse_message(b"READY"), ("ready", ""))
        self.assertEqual(parse_message(b"ERROR:model"), ("error", "model"))
        self.assertEqual(parse_message(b"TEXT:"), ("text", ""))
        self.assertIsNone(parse_message(b"TEXT:%%%"))
        self.assertIsNone(parse_message(b"unknown"))

    def test_48khz_stereo_audio_is_downmixed_to_16khz(self):
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.Int16)
        frame = array("h", [1000, 3000] * 960).tobytes()
        output = array("h")
        output.frombytes(pcm_frame(frame, fmt))
        self.assertEqual(len(output), 320)
        self.assertTrue(all(value == 2000 for value in output))

    def test_voice_gate_rejects_silence_and_flushes_a_phrase(self):
        gate = Utterances()
        silence = bytes(640)
        voice = array("h", [4000, -4000] * 160).tobytes()
        for _ in range(150):
            self.assertIsNone(gate.feed(silence))
        self.assertIsNone(gate.flush())
        for _ in range(25):
            self.assertIsNone(gate.feed(voice))
        for _ in range(39):
            self.assertIsNone(gate.feed(silence))
        result = gate.feed(silence)
        self.assertIsNotNone(result)
        self.assertEqual(len(result), 65 * 640)
        self.assertIsNone(gate.flush())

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
        self.assertFalse(controller.poll.isActive())

    def test_stop_mic_flushes_final_phrase_before_saving(self):
        controller = LocalDictation()
        controller.active = controller.ready = True
        voice = array("h", [4000, -4000] * 160).tobytes()
        for _ in range(25):
            controller.segmenter.feed(voice)
        with patch.object(controller, "_send_next") as send:
            controller.finish()
            self.assertTrue(controller.finishing)
            self.assertEqual(len(controller.queue), 1)
            self.assertEqual(len(controller.queue[0]), 25 * 640)
            send.assert_called()
        controller.stop()

    def test_composer_inserts_phrases_and_save_after_stop(self):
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
        self.assertEqual(saved, [])
        composer.save_button.click()
        composer.insert_phrase("late phrase")
        self.assertEqual(saved, [("First point Second point", "note")])
        self.assertEqual(composer.editor.toPlainText(), "First point Second point")
        composer.set_content("OCR", "ocr")
        self.assertTrue(composer.mic_button.isHidden())

    def test_missing_engine_error_is_visible(self):
        composer = NoteComposer(lambda *_: None, lambda: None)
        self.addCleanup(composer.close)
        composer.show()
        composer.dictation.status.emit("Whisper runtime missing. Reinstall SideDock v1.0.2.")
        self.assertIn("Whisper runtime missing", composer.mic_status.text())
        self.assertFalse(composer.dictation.active)


if __name__ == "__main__":
    unittest.main()
