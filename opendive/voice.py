"""Local speech-to-text. Runs in its own uv environment, prints JSON lines.

Audio is captured with ffmpeg. Silero finds speech, Smart Turn judges from the
way you trail off whether you have finished or are just pausing, and
faster-whisper transcribes, all on this machine. Nothing is written to disk.
"""
import ctypes
import glob
import hashlib
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import numpy as np

RATE, CHUNK = 16000, 512              # 32 ms, the size Silero works in
SECOND = RATE / CHUNK                 # chunks per second
START = 4                             # ~130 ms of speech before we believe it
PRE_ROLL = int(0.7 * SECOND)          # keep what came just before that
FIRST_LOOK = int(0.4 * SECOND)        # silence before asking "was that the end?"
MIN_SPEECH = int(0.2 * SECOND)
MAX_LEN = int(60 * SECOND)
MIN_LEVEL = 0.004                     # quieter than this is never the user
TURN_URL = ("https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/"
            "f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx")
TURN_SHA = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"


def emit(**kw):
    print(json.dumps(kw), flush=True)


class Turn:
    """Smart Turn: has the speaker finished, or only paused?"""

    def __init__(self, folder):
        import onnxruntime as ort
        from faster_whisper.feature_extractor import FeatureExtractor
        path = Path(folder) / TURN_URL.rsplit("/", 1)[1]
        if not path.exists():
            data = urllib.request.urlopen(TURN_URL, timeout=30).read()
            if hashlib.sha256(data).hexdigest() != TURN_SHA:
                raise RuntimeError("the turn model did not download correctly")
            path.write_bytes(data)
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.features = FeatureExtractor(feature_size=80, chunk_length=8)

    def finished(self, audio):
        """Probability from 0 to 1, judged on the last 8 seconds."""
        n = 8 * RATE
        audio = audio[-n:]
        audio = np.pad(audio, (n - len(audio), 0))
        audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
        mel = self.features(audio.astype(np.float32))[:, :800].astype(np.float32)
        return float(self.session.run(None, {"input_features": mel[None]})[0].ravel()[0])


# Nobody ends a request on one of these.
UNFINISHED = set("""a an and are as at because but can could from how if into is it's its my of
or our please than the their to um uh uhm er hmm until was we were when where which while who will
with would your i i'm i'll let's""".split())
SURE = 0.7                            # how certain Smart Turn must be


def trails_off(text):
    """The words themselves say there is more to come."""
    text = text.strip().lower()
    last = text.rstrip(".,!?… -").split()[-1:]
    return text.endswith((",", "...", "…", "-")) or (bool(last) and last[0] in UNFINISHED
                                                     and not text.endswith("?"))


def speech_detector():
    """Returns f(recent audio) -> probability that someone is speaking right now."""
    from faster_whisper.vad import get_vad_model
    model = get_vad_model()
    return lambda audio: float(np.asarray(model(audio)).ravel()[-2:].max())


def utterances(read, detect, turn, patience, transcribe=lambda audio: ""):
    """Yield one float32 array for each thing the user says."""
    recent, buf, streak, spoken, quiet, asked = [], None, 0, 0, 0, False
    while True:
        raw = read(CHUNK * 2)
        if len(raw) < CHUNK * 2:
            return
        chunk = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
        recent = (recent + [chunk])[-int(SECOND):]
        loud = float(np.sqrt((chunk ** 2).mean())) > MIN_LEVEL
        speech = loud and detect(np.concatenate(recent)) > (0.5 if buf is None else 0.35)
        if buf is None:
            streak = streak + 1 if speech else 0
            if streak >= START:
                buf, spoken, quiet, asked = recent[-PRE_ROLL:], streak, 0, False
                emit(event="speech")
            continue
        buf.append(chunk)
        spoken += speech
        quiet = 0 if speech else quiet + 1
        if speech:
            asked = False                     # they went on; judge the next pause afresh
        if len(buf) % int(SECOND) == 0:
            emit(event="still")
        done = quiet >= patience * SECOND or len(buf) >= MAX_LEN
        if not done and not asked and quiet >= FIRST_LOOK:
            asked = True
            said = np.concatenate(buf)
            done = (turn is not None and turn.finished(said) > SURE
                    and not trails_off(transcribe(said)))
        if done:
            if spoken >= MIN_SPEECH:
                yield np.concatenate(buf)
            else:
                emit(event="text", text="")
            buf, recent, streak = None, [], 0


def load(name, device, cpu_name="small.en"):
    """Return (model, device actually used, why the GPU was not used)."""
    from faster_whisper import WhisperModel
    why = ""
    if device == "cuda":
        try:
            import nvidia
            for lib in ("libcublasLt.so.12", "libcublas.so.12", "libcudnn.so.9"):
                path = next(f for d in nvidia.__path__ for f in glob.glob(f"{d}/*/lib/{lib}"))
                ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
            model = WhisperModel(name, device="cuda", compute_type="float16")
            # The first run compiles GPU kernels; get it over with now.
            list(model.transcribe(np.zeros(RATE, np.float32), language="en")[0])
            return model, "GPU", ""
        except Exception as e:
            why = f"{type(e).__name__}: {e}"
            name = cpu_name            # big models are too slow without a GPU
    return WhisperModel(name, device="cpu", compute_type="int8"), "CPU", why


def main():
    name, device, language, source, folder, patience = sys.argv[1:7]
    if language != "en":
        name = name.removesuffix(".en")      # those models only know English
    model, used, why = load(name, device, "small.en" if language == "en" else "small")
    try:
        turn = Turn(folder)
        turn.finished(np.zeros(RATE, np.float32))
    except Exception as e:
        turn = None                           # still works, just waits out every pause
        print(f"No turn detection: {e}", file=sys.stderr, flush=True)
    detect = speech_detector()
    mic = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-f", "pulse",
         "-fragment_size", "960", "-i", source, "-ac", "1", "-ar", str(RATE),
         "-f", "s16le", "-flush_packets", "1", "-"], stdout=subprocess.PIPE)

    def transcribe(audio):
        segs, _ = model.transcribe(audio, beam_size=1, vad_filter=True,
                                   language=None if language == "auto" else language,
                                   condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.6).strip()

    emit(event="ready", device=used, why=why)
    try:
        for audio in utterances(mic.stdout.read, detect, turn, float(patience),
                                transcribe if used == "GPU" else lambda a: ""):
            emit(event="text", text=transcribe(audio))
    finally:
        mic.terminate()


if __name__ == "__main__":
    main()
