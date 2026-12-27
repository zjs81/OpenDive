# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "kokoro-onnx", "piper-tts<2", "onnxruntime-gpu", "numpy",
#   "pocket-tts>=4,<5", "tokenizers<1", "torch==2.11.0+cu128",
#   "nvidia-cublas-cu12", "nvidia-cudnn-cu12>=9,<10",
#   "nvidia-cuda-runtime-cu12", "nvidia-cufft-cu12",
# ]
# [tool.uv]
# # The CPU build of onnxruntime overwrites the GPU one, so leave it out.
# override-dependencies = ["onnxruntime ; sys_platform == 'never'"]
# # CUDA 12 on purpose: it shares its libraries with onnxruntime above.
# [tool.uv.sources]
# torch = { index = "pytorch-gpu" }
# [[tool.uv.index]]
# name = "pytorch-gpu"
# url = "https://download.pytorch.org/whl/cu128"
# explicit = true
# ///
"""Local text-to-speech: Kokoro on the GPU, Pocket TTS on either, Piper on the CPU.

Reads JSON lines on stdin: {"say": text}, {"stop": true} or {"voice": name}.
Only one model is ever loaded. OpenDive restarts this process to change engine or
device, because that is the only way to give back all of the GPU memory.
Kokoro voices look like "af_heart", Pocket voices like "pocket:alba" and Piper
voices like "en_US-lessac-medium". Engines are called with (text, voice) and
return (sample rate, iterable of 16-bit PCM chunks).
"""
import gc
import hashlib
import json
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
FALLBACK = "en_US-lessac-medium"


def fetch(name, folder):
    """Download once, and only keep the file if it is exactly the one we expect."""
    path = folder / name
    if not path.exists():
        part = path.with_suffix(".part")
        digest = hashlib.sha256()
        with urllib.request.urlopen(KOKORO + name, timeout=30) as r, open(part, "wb") as f:
            while block := r.read(1 << 20):
                digest.update(block)
                f.write(block)
        if digest.hexdigest() != FILES[name]:
            raise RuntimeError(f"{name} did not download correctly")
        part.rename(path)
    return str(path)


def pcm(audio):
    return (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()


class Kokoro:
    label = "Kokoro on the GPU"

    def __init__(self, folder):
        import nvidia  # noqa: F401  (the CUDA libraries live in this package)
        import onnxruntime as ort
        from kokoro_onnx import Kokoro as Model
        ort.preload_dlls()
        ort.set_default_logger_severity(3)
        session = ort.InferenceSession(fetch("kokoro-v1.0.onnx", folder), providers=[
            ("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC",
                                       "arena_extend_strategy": "kSameAsRequested"}),
            "CPUExecutionProvider"])
        if "CUDAExecutionProvider" not in session.get_providers():
            raise RuntimeError("the GPU is not available")
        self.model = Model.from_session(session, fetch("voices-v1.0.bin", folder))
        # The GPU sets itself up afresh for new sentence lengths; get the slow ones over with.
        for text in ("Okay.", "Sure, opening that now.",
                     "Done, the name is filled in and I left the rest of the form alone.",
                     "I found three of them, but the second one is missing a date, so I left "
                     "it as it was. Do you want me to open it and take a look?"):
            self(text, "af_heart")

    def __call__(self, text, voice):
        # The first letter of a voice is its accent: a = American, b = British.
        lang = "en-gb" if voice.startswith("b") else "en-us"
        audio, rate = self.model.create(text, voice=voice, speed=1.0, lang=lang)
        return rate, [pcm(audio)]


class Pocket:
    """Kyutai's Pocket TTS. Streams, so speech starts before the sentence is finished."""

    def __init__(self, folder, device="cpu"):
        import torch
        from pocket_tts import TTSModel
        self.model, self.voices, self.why = TTSModel.load_model(), {}, ""
        if device == "cuda":
            try:
                if not torch.cuda.is_available():
                    raise RuntimeError("the GPU is not available")
                self.model.to("cuda")
                state = self.model.get_state_for_audio_prompt("alba")
                for _ in range(2):             # the first runs set the GPU up
                    list(self.model.generate_audio_stream(state, "Sure, opening that now."))
            except Exception as e:
                self.why = f"{type(e).__name__}: {e}"
                self.model, device = TTSModel.load_model(), "cpu"
        self.label = f"Pocket TTS on the {'GPU' if device == 'cuda' else 'CPU'}"

    def __call__(self, text, voice):
        name = voice.removeprefix("pocket:")
        if name not in self.voices:
            self.voices[name] = self.model.get_state_for_audio_prompt(name)
        stream = self.model.generate_audio_stream(self.voices[name], text)
        return self.model.sample_rate, (pcm(chunk.detach().cpu().numpy()) for chunk in stream)


class Piper:
    label = "Piper on the CPU"

    def __init__(self, folder):
        self.folder, self.voices = folder, {}

    def __call__(self, text, voice):
        if voice not in self.voices:
            model = self.folder / f"{voice}.onnx"
            if not model.exists():
                subprocess.run([sys.executable, "-m", "piper.download_voices", voice,
                                "--data-dir", str(self.folder)], check=True, stdout=sys.stderr)
            from piper import PiperVoice
            self.voices[voice] = PiperVoice.load(model)
        chunks = list(self.voices[voice].synthesize(text))
        return chunks[0].sample_rate, [c.audio_int16_bytes for c in chunks]


class Speaker:
    def __init__(self, folder, sink, device):
        self.folder, self.sink, self.device = folder, sink, device
        self.engine = self.voice = None
        self.todo, self.lock = queue.Queue(), threading.Lock()
        self.gen, self.player = 0, None        # gen is bumped by hush, making older audio stale
        self.ready = queue.Queue()             # (gen, rate, pcm) waiting to be played

    def load(self, kind):
        if type(self.engine) is not kind:
            self.engine = None                 # drop the old model before loading another
            gc.collect()
            self.engine = kind(self.folder, *((self.device,) if kind is Pocket else ()))
        return self.engine

    def use(self, voice):
        """Switch voice, falling back to Piper if it can't run. Reports the result."""
        kind = Pocket if voice.startswith("pocket:") else Piper if "-" in voice else Kokoro
        why = ""
        try:
            engine = self.load(kind)
            why = getattr(engine, "why", "")
            list(engine("Ready.", voice)[1])   # warm up, and prove the voice exists
        except Exception as e:
            why = f"{voice}: {type(e).__name__}: {e}"
            kind, voice = Piper, FALLBACK
            engine = self.load(kind)
            list(engine("Ready.", voice)[1])
        self.voice = voice
        print(json.dumps({"ready": engine.label, "voice": voice, "why": why}), flush=True)

    def make(self):
        """Thread 1: turn text into audio, running ahead of what is being played."""
        while True:
            gen, msg = self.todo.get()
            try:
                if "voice" in msg:
                    self.use(msg["voice"])
                elif gen == self.gen:
                    rate, chunks = self.engine(msg["say"], self.voice)
                    for chunk in chunks:
                        if gen != self.gen:
                            break
                        self.ready.put((gen, rate, chunk))
            except Exception as e:
                print(f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)

    def play(self):
        """Thread 2: play it, joining sentences into one stream so there are no gaps."""
        p, now, ends = None, None, 0.0         # ends: when what we've written will run out
        while True:
            try:
                wait = max(0.05, ends - time.monotonic() - 0.05) if p else None
                gen, rate, chunk = self.ready.get(timeout=wait)
            except queue.Empty:
                self.finish(p)
                p = None
                continue
            if p and now != (gen, rate):
                self.finish(p)
                p = None
            with self.lock:
                if gen != self.gen:            # hushed while it was waiting
                    continue
                if not p:
                    target = ["--target", self.sink] if self.sink else []
                    p = self.player = subprocess.Popen(
                        ["pw-cat", "-p", "--raw", "--format", "s16", "--channels", "1",
                         "--rate", str(rate), *target, "-"], stdin=subprocess.PIPE)
                    now, ends = (gen, rate), time.monotonic()
            try:
                p.stdin.write(chunk)
                p.stdin.flush()
                ends = max(ends, time.monotonic()) + len(chunk) / 2 / rate
            except BrokenPipeError:            # hushed: the player was killed
                self.finish(p)
                p = None

    @staticmethod
    def finish(p):
        try:
            p.stdin.close()
        except BrokenPipeError:
            pass
        p.wait()

    def hush(self):
        with self.lock:
            self.gen += 1
            if self.player and self.player.poll() is None:
                self.player.kill()


def main():
    voice, folder, sink, device = sys.argv[1:5]
    speaker = Speaker(Path(folder), sink, device)
    speaker.todo.put((0, {"voice": voice}))
    for job in (speaker.make, speaker.play):
        threading.Thread(target=job, daemon=True).start()
    for line in sys.stdin:
        msg = json.loads(line)
        speaker.hush() if msg.get("stop") else speaker.todo.put((speaker.gen, msg))


if __name__ == "__main__":
    main()
