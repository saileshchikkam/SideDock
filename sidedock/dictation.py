"""On-device note dictation with a persistent, bundled Whisper.cpp worker.

Audio is held in bounded RAM buffers only. No cloud, audio files, or listening
outside a user-initiated note session. The worker loads the model once per mic
session and returns completed utterances over a private subprocess pipe.
"""
from array import array
from collections import deque
import ctypes
from math import sqrt
import os
from pathlib import Path
import struct
import sys

from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices, QAudio

MODEL_NAME = "ggml-small.en-q5_1.bin"
FRAME_SAMPLES = 320  # 20 ms at 16 kHz
MAX_PENDING = 4


def runtime_dir():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "whisper"
    return Path(__file__).resolve().parents[1] / "build" / "whisper-runtime"


def parse_message(line):
    if line == b"READY":
        return "ready", ""
    if line.startswith(b"ERROR:"):
        return "error", line[6:].decode("ascii", errors="replace")
    if line.startswith(b"TEXT:"):
        try:
            return "text", bytes.fromhex(line[5:].decode("ascii")).decode("utf-8")
        except (ValueError, UnicodeError):
            return None
    return None


def pcm_frame(data, fmt):
    """Convert one 20 ms frame of native microphone PCM to 16 kHz mono int16."""
    sf = fmt.sampleFormat()
    formats = {
        QAudioFormat.UInt8: ("B", 128.0, 128.0),
        QAudioFormat.Int16: ("h", 0.0, 32768.0),
        QAudioFormat.Int32: ("i", 0.0, 2147483648.0),
        QAudioFormat.Float: ("f", 0.0, 1.0),
    }
    if sf not in formats:
        raise ValueError("Unsupported microphone format")
    code, offset, scale = formats[sf]
    raw = array(code)
    raw.frombytes(data)
    channels = fmt.channelCount()
    mono = [sum((v - offset) / scale for v in raw[i:i+channels]) / channels
            for i in range(0, len(raw), channels)]
    if not mono:
        return b""
    # Average the input interval for each output sample (anti-aliasing for
    # typical 44.1/48 kHz microphones). No per-sample Python work at idle.
    out = array("h")
    for i in range(FRAME_SAMPLES):
        left = min(len(mono) - 1, i * len(mono) // FRAME_SAMPLES)
        right = max(left + 1, (i + 1) * len(mono) // FRAME_SAMPLES)
        value = sum(mono[left:right]) / (right - left)
        if not (-1.0 <= value <= 1.0):
            value = 0.0 if value != value else max(-1.0, min(1.0, value))
        out.append(max(-32768, min(32767, int(value * 32768))))
    return out.tobytes()


class Utterances:
    """Energy-based speech gate, pre-roll, pause boundary and hard duration cap."""
    def __init__(self):
        self.pre = deque(maxlen=15)
        self.frames = []
        self.voiced = 0
        self.quiet = 0
        self.noise = 100.0

    def feed(self, frame):
        samples = array("h")
        samples.frombytes(frame)
        rms = sqrt(sum(v * v for v in samples) / max(1, len(samples)))
        speech = rms >= max(220.0, self.noise * 3.0)
        if not self.frames:
            if not speech:
                self.noise = min(1000.0, self.noise * 0.97 + rms * 0.03)
                self.pre.append(frame)
                return None
            self.frames = list(self.pre)
            self.pre.clear()
        self.frames.append(frame)
        if speech:
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if self.quiet >= 40 or len(self.frames) >= 750:
            return self.flush()
        return None

    def flush(self):
        # At least 160 ms voiced, and avoid sending a silence-only frame.
        data = b"".join(self.frames) if self.voiced >= 8 else None
        self.frames = []
        self.voiced = self.quiet = 0
        self.pre.clear()
        return data


class LocalDictation(QObject):
    phrase = Signal(str)
    status = Signal(str)
    active_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self.process.readAllStandardError)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._failed)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._timed_out)
        self.poll = QTimer(self)
        self.poll.setInterval(30)
        self.poll.timeout.connect(self._capture)
        self.active = False
        self.buffer = b""
        self.audio_buffer = b""
        self.source = None
        self.device = None
        self.fmt = None
        self.native_frame_bytes = 0
        self.segmenter = Utterances()
        self.queue = deque()
        self.ready = self.busy = self.finishing = False

    def start(self):
        if self.active or self.process.state() != QProcess.NotRunning:
            return
        if sys.platform != "win32":
            self.status.emit("Local dictation requires Windows.")
            return
        root = runtime_dir()
        # PF_AVX2_INSTRUCTIONS_AVAILABLE: OS-aware CPU feature check.
        optimized = root / "sidedock-whisper-avx2.exe"
        exe = optimized if optimized.is_file() and ctypes.windll.kernel32.IsProcessorFeaturePresent(40) else root / "sidedock-whisper.exe"
        if not exe.is_file() or not (root / MODEL_NAME).is_file():
            self.status.emit("Whisper runtime missing. Reinstall SideDock v1.0.2.")
            return
        self.buffer = self.audio_buffer = b""
        self.queue.clear()
        self.segmenter = Utterances()
        self.ready = self.busy = self.finishing = False
        self.active = True
        self.active_changed.emit(True)
        self.status.emit("Loading offline Whisper Small English…")
        self.timeout.start(60000)
        self.process.setWorkingDirectory(str(root))
        self.process.start(str(exe), [MODEL_NAME, str(min(4, os.cpu_count() or 1))])

    def _start_capture(self):
        audio = QMediaDevices.defaultAudioInput()
        if audio.isNull():
            raise RuntimeError("No default microphone")
        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.Int16)
        if not audio.isFormatSupported(fmt):
            fmt = audio.preferredFormat()
        if fmt.sampleRate() < 8000 or fmt.channelCount() < 1 or fmt.bytesPerFrame() < 1:
            raise RuntimeError("Unsupported microphone")
        self.fmt = fmt
        self.native_frame_bytes = max(1, fmt.sampleRate() // 50) * fmt.bytesPerFrame()
        self.source = QAudioSource(audio, fmt, self)
        self.device = self.source.start()
        if self.device is None or not self.device.isOpen():
            raise RuntimeError("Microphone cannot be opened")
        self.poll.start()
        self.status.emit("Listening offline · speak naturally and pause between points.")

    def _capture(self):
        if not self.active or self.device is None:
            return
        try:
            if self.source.state() == QAudio.State.StoppedState:
                raise RuntimeError("Microphone stopped")
            self.audio_buffer += bytes(self.device.readAll())
            if len(self.audio_buffer) > self.native_frame_bytes * 100:
                raise RuntimeError("Microphone buffer overflow")
            while len(self.audio_buffer) >= self.native_frame_bytes:
                frame, self.audio_buffer = (self.audio_buffer[:self.native_frame_bytes],
                                            self.audio_buffer[self.native_frame_bytes:])
                segment = self.segmenter.feed(pcm_frame(frame, self.fmt))
                if segment:
                    self._enqueue(segment)
                    if not self.active:
                        return
        except (RuntimeError, ValueError, OSError):
            self.stop()
            self.status.emit("Microphone unavailable or interrupted. Check Windows microphone access.")

    def _release_capture(self):
        self.poll.stop()
        self.device = None
        if self.source is not None:
            self.source.stop()
            self.source.deleteLater()
            self.source = None
        self.audio_buffer = b""

    def _enqueue(self, pcm):
        if len(self.queue) >= MAX_PENDING:
            self.stop()
            self.status.emit("Speech is arriving faster than the CPU can transcribe. Try shorter points.")
            return
        self.queue.append(pcm)
        self._send_next()

    def _send_next(self):
        if not self.active or not self.ready or self.busy:
            return
        if self.queue:
            data = self.queue.popleft()
            self.busy = True
            self.timeout.start(120000)
            if self.process.write(struct.pack("<I", len(data)//2) + data) < 0:
                self.stop()
                self.status.emit("Whisper worker stopped unexpectedly.")
        elif self.finishing:
            self.stop()
            self.status.emit("Dictation complete. Review and save your note.")

    def finish(self):
        """Explicit Stop mic: flush the final utterance, then release worker."""
        if not self.active or self.finishing:
            return
        if not self.ready:
            self.stop()
            return
        self.finishing = True
        self._release_capture()
        final = self.segmenter.flush()
        self.status.emit("Finishing transcription…")
        if final:
            self._enqueue(final)
        self._send_next()

    def stop(self):
        """Immediate cancel on collapse, hide, cancel or quit; no late text."""
        self.timeout.stop()
        was_active = self.active
        self.active = False
        self.ready = self.busy = self.finishing = False
        self.buffer = b""
        self.queue.clear()
        self._release_capture()
        self.segmenter = Utterances()
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
        if was_active:
            self.active_changed.emit(False)
            self.status.emit("Microphone off.")

    def _read(self):
        chunk = bytes(self.process.readAllStandardOutput())
        if not self.active:
            return
        self.buffer += chunk
        while b"\n" in self.buffer and self.active:
            line, self.buffer = self.buffer.split(b"\n", 1)
            message = parse_message(line.rstrip(b"\r"))
            if message is None:
                continue
            kind, value = message
            if kind == "ready" and not self.ready:
                self.timeout.stop()
                self.ready = True
                try:
                    self._start_capture()
                except (RuntimeError, ValueError, OSError):
                    self.stop()
                    self.status.emit("Cannot open microphone. Check Windows microphone settings.")
            elif kind == "text" and self.busy:
                self.timeout.stop()
                self.busy = False
                if value.strip():
                    self.phrase.emit(value)
                self._send_next()
            elif kind == "error":
                self.stop()
                self.status.emit("Offline Whisper failed. Reinstall or check available memory.")
        if len(self.buffer) > 1024 * 1024:
            self.stop()
            self.status.emit("Invalid Whisper worker response.")

    def _timed_out(self):
        self.stop()
        self.status.emit("Offline speech timed out. Try a shorter utterance.")

    def _failed(self, _error):
        if self.active:
            self.stop()
            self.status.emit("Unable to start offline Whisper.")

    def _finished(self, *_):
        if self.active:
            self.stop()
            self.status.emit("Offline Whisper ended unexpectedly.")
