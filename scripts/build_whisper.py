"""Build the pinned local speech worker and verify its bundled model."""
import hashlib
import ctypes
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import wave

ROOT = Path(__file__).resolve().parents[1]
SOURCE_COMMIT = "a8d002cfd879315632a579e73f0148d06959de36"
MODEL_NAME = "ggml-small.en-q5_1.bin"
MODEL_URL = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/"
             "fb5ed9369c26eaf08392504d8446da431e0fffb9/" + MODEL_NAME)
MODEL_SHA256 = "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30"
OUTPUT = ROOT / "build" / "whisper-runtime"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_model(destination):
    if destination.is_file() and digest(destination) == MODEL_SHA256:
        return
    temporary = destination.with_suffix(".part")
    try:
        request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "SideDock-build"})
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        if digest(temporary) != MODEL_SHA256:
            raise RuntimeError("Whisper model SHA-256 mismatch")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def verify_runtime(runtime, fixture, worker="sidedock-whisper.exe"):
    """Decode actual speech using the exact worker and model, not a mock."""
    with wave.open(str(fixture), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
        data = wav.readframes(wav.getnframes())
    if len(data) > 640000:
        raise RuntimeError("Speech fixture exceeds worker frame limit")
    frame = struct.pack("<I", len(data) // 2) + data + struct.pack("<I", 0)
    start = time.perf_counter()
    result = subprocess.run(
        [str(runtime / worker), MODEL_NAME, "4"],
        cwd=runtime, input=frame, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=180, check=True,
    )
    lines = result.stdout.splitlines()
    if b"READY" not in lines:
        raise RuntimeError("Whisper model failed to initialize")
    phrases = [bytes.fromhex(line[5:].decode("ascii")).decode("utf-8")
               for line in lines if line.startswith(b"TEXT:")]
    transcript = " ".join(phrases).lower()
    if not all(word in transcript for word in ("country", "ask", "you")):
        raise RuntimeError("Whisper failed known speech fixture")
    print(f"PASS: {worker} decoded speech in {time.perf_counter()-start:.2f}s")


def main():
    if sys.platform != "win32":
        raise SystemExit("Build Windows speech runtime on Windows.")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    source = ROOT / "build" / "whisper-source"
    if not source.exists():
        subprocess.run(["git", "init", str(source)], check=True)
        subprocess.run(["git", "-C", str(source), "remote", "add", "origin",
                        "https://github.com/ggml-org/whisper.cpp.git"], check=True)
    subprocess.run(["git", "-C", str(source), "fetch", "--depth=1", "origin", SOURCE_COMMIT], check=True)
    subprocess.run(["git", "-C", str(source), "checkout", "--detach", "FETCH_HEAD"], check=True)
    actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if actual != SOURCE_COMMIT:
        raise RuntimeError("Unexpected whisper.cpp source")
    for variant, avx2 in (("sidedock-whisper.exe", False), ("sidedock-whisper-avx2.exe", True)):
        build = ROOT / "build" / ("whisper-native-avx2" if avx2 else "whisper-native")
        subprocess.run(["cmake", "-S", str(ROOT / "native" / "whisper"), "-B", str(build),
                        "-A", "x64", f"-DWHISPER_SOURCE={source}",
                        f"-DSIDEDOCK_AVX2={'ON' if avx2 else 'OFF'}"], check=True)
        subprocess.run(["cmake", "--build", str(build), "--config", "Release",
                        "--target", "sidedock-whisper", "--parallel", "2"], check=True)
        candidates = list(build.rglob("sidedock-whisper.exe"))
        if len(candidates) != 1:
            raise RuntimeError("Expected one native Whisper worker")
        shutil.copy2(candidates[0], OUTPUT / variant)
    shutil.copy2(source / "LICENSE", OUTPUT / "whisper.cpp-LICENSE.txt")
    # OpenAI Whisper code and weights are MIT licensed. Include the upstream
    # license from the pinned OpenAI repository revision as attribution.
    url = "https://raw.githubusercontent.com/openai/whisper/v20240930/LICENSE"
    with urllib.request.urlopen(url, timeout=60) as response:
        (OUTPUT / "OpenAI-Whisper-LICENSE.txt").write_bytes(response.read())
    download_model(OUTPUT / MODEL_NAME)
    verify_runtime(OUTPUT, source / "samples" / "jfk.wav")
    if ctypes.windll.kernel32.IsProcessorFeaturePresent(40):
        verify_runtime(OUTPUT, source / "samples" / "jfk.wav", "sidedock-whisper-avx2.exe")
    else:
        print("AVX2 worker compiled; runtime test skipped on non-AVX2 host.")
    print("Whisper runtime SHA-256:", digest(OUTPUT / MODEL_NAME))


if __name__ == "__main__":
    main()
