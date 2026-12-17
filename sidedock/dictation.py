"""Optional local Windows desktop speech recognition.

The helper uses the installed System.Speech recognizer, not Win+H/Azure.
No audio is saved or sent by SideDock. The child emits finalized phrases.
"""
import base64
import binascii
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$engine = $null
try {
    Add-Type -AssemblyName System.Speech
    $available = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers())
    if ($available.Count -eq 0) {
        [Console]::WriteLine('ERROR:no-recognizer')
        exit 2
    }
    $culture = [System.Globalization.CultureInfo]::CurrentUICulture.Name
    $choice = $available | Where-Object { $_.Culture.Name -eq $culture } | Select-Object -First 1
    if ($null -eq $choice) {
        $choice = $available | Where-Object { $_.Culture.Name -like 'en-*' } | Select-Object -First 1
    }
    if ($null -eq $choice) { $choice = $available[0] }
    $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($choice)
    $engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
    $engine.SetInputToDefaultAudioDevice()
    $engine.BabbleTimeout = [TimeSpan]::FromSeconds(10)
    [Console]::WriteLine('READY:' + $choice.Culture.Name)
    [Console]::Out.Flush()
    while (Get-Process -Id SIDEDOCK_PARENT_PID -ErrorAction SilentlyContinue) {
        $result = $engine.Recognize([TimeSpan]::FromSeconds(2))
        if ($null -ne $result -and $result.Text) {
            $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($result.Text))
            [Console]::WriteLine('TEXT:' + $encoded)
            [Console]::Out.Flush()
        }
    }
} catch {
    [Console]::WriteLine('ERROR:recognizer-unavailable')
    exit 3
} finally {
    if ($null -ne $engine) { $engine.Dispose() }
}
"""


def speech_command():
    """Use a fixed, system-owned PowerShell executable; no user text in commands."""
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    program = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = SCRIPT.replace("SIDEDOCK_PARENT_PID", str(os.getpid()))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return str(program), ["-NoLogo", "-NoProfile", "-NonInteractive",
                          "-WindowStyle", "Hidden", "-EncodedCommand", encoded]


def parse_message(line):
    """Parse a single framed helper line without interpreting speech as code."""
    kind, sep, value = line.partition(b":")
    if not sep:
        return None
    if kind == b"TEXT":
        try:
            return "text", base64.b64decode(value, validate=True).decode("utf-8")
        except (ValueError, UnicodeError, binascii.Error):
            return None
    if kind in (b"READY", b"ERROR"):
        return kind.decode("ascii").lower(), value.decode("ascii", errors="replace")
    return None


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
        self.active = False
        self.buffer = b""

    def start(self):
        if self.active or self.process.state() != QProcess.NotRunning:
            return
        if sys.platform != "win32":
            self.status.emit("Local dictation requires Windows.")
            return
        program, args = speech_command()
        self.buffer = b""
        self.active = True
        self.active_changed.emit(True)
        self.status.emit("Starting local microphone…")
        self.timeout.start(15000)
        self.process.start(program, args)

    def stop(self):
        self.timeout.stop()
        was_active = self.active
        self.active = False
        self.buffer = b""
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
            if kind == "ready":
                self.timeout.stop()
                self.status.emit(f"Listening locally ({value}). Stop before saving.")
            elif kind == "text":
                self.phrase.emit(value)
            elif kind == "error":
                self.stop()
                if value == "no-recognizer":
                    self.status.emit("No compatible local desktop speech recognizer installed.")
                else:
                    self.status.emit("Local speech unavailable. Check microphone access and installed speech language.")
        if len(self.buffer) > 1024 * 1024:
            self.stop()
            self.status.emit("Dictation stopped: invalid helper output.")

    def _timed_out(self):
        self.stop()
        self.status.emit("Local speech did not start. Check Windows speech and microphone settings.")

    def _failed(self, _error):
        if self.active:
            self.stop()
            self.status.emit("Unable to start local Windows dictation.")

    def _finished(self, *_):
        if self.active:
            self.stop()
            self.status.emit("Dictation ended.")
