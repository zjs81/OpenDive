"""Keeps the voice helper processes: echo canceller, listener and speaker."""
import json
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from .config import DATA_DIR, STATE_DIR

HERE = Path(__file__).parent
CUDA = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12>=9,<10"]
AEC_CONF = """
context.spa-libs = {{ audio.convert.* = audioconvert/libspa-audioconvert  support.* = support/libspa-support }}
context.modules = [
  {{ name = libpipewire-module-rt flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-echo-cancel args = {{
      library.name = aec/libspa-aec-webrtc
      audio.channels = 1  audio.position = [ MONO ]
      capture.props = {{ node.name = opendive_capture {source} }}
      source.props = {{ node.name = opendive_mic node.description = "OpenDive microphone" priority.session = 0 }}
      sink.props = {{ node.name = opendive_speaker node.description = "OpenDive voice" priority.session = 0 }}
      playback.props = {{ node.name = opendive_playback {sink} }}
  }} }}
]
"""


def uv(script, *packages):
    cmd = ["uv", "run", "--no-project", "--python", "3.12"]
    for p in packages:
        cmd += ["--with", p]
    return cmd + [str(HERE / script)]


def sample_file(voice):
    """A recorded sample, so trying a voice doesn't load its model."""
    return HERE / "samples" / (voice.replace(":", "_") + ".ogg")


def engine_of(voice, device):
    """What has to be loaded for a voice. Mirrors the choice in speak.py."""
    return f"pocket-{device}" if voice.startswith("pocket:") else "piper" if "-" in voice else "kokoro"


def words(text):
    return re.findall(r"[a-z0-9']+", text.lower())


class Stopped(Exception):
    pass


class Audio:
    """on_state(str), on_text(str), on_error(str) run on helper threads."""

    def __init__(self, cfg, on_state, on_text, on_error):
        self.cfg, self.on_state, self.on_text, self.on_error = cfg, on_state, on_text, on_error
        self.procs = {}
        self.lock = threading.Lock()
        self.run = 0               # bumped by stop(), so stale threads give up
        self.on = False
        self.device = ""
        self.hearing_since = 0.0
        self.pending = ""
        self.said = deque(maxlen=6)
        self.sink = ""
        self.held = []             # replies that came while the user was talking
        self.can_speak = False

    def hearing(self):
        """True from when speech starts until it is transcribed."""
        return time.monotonic() - self.hearing_since < 5      # refreshed every second

    def _spawn(self, run, name, cmd, **kw):
        """Start a helper, unless this run was stopped or restarted meanwhile."""
        with self.lock:
            if run != self.run:
                raise Stopped
            with open(STATE_DIR / f"{name}.log", "w") as log:
                self.procs[name] = subprocess.Popen(cmd, stderr=log, text=True, **kw)
            return self.procs[name]

    def start(self):
        missing = [c for c in ("uv", "ffmpeg", "pw-cat", "pipewire") if not shutil.which(c)]
        if missing:
            return self.on_error("Voice needs these installed: " + ", ".join(missing))
        self.on = True
        self.on_state("loading")
        threading.Thread(target=self._start, args=(self.run,), daemon=True).start()

    def restart(self):
        """Apply settings that the helpers only read when they start."""
        if self.on:
            self.stop()
            self.start()

    def _start(self, run):
        try:
            self._run(run)
        except Stopped:
            pass

    def _run(self, run):
        target = lambda n: f'target.object = "{n}"' if n else ""
        conf = STATE_DIR / "echo-cancel.conf"
        conf.write_text(AEC_CONF.format(source=target(self.cfg["audio_source"]),
                                        sink=target(self.cfg["audio_sink"])))
        aec = self._spawn(run, "echo", ["pipewire", "-c", str(conf)], stdout=subprocess.DEVNULL)
        time.sleep(0.8)
        echo_free = aec.poll() is None
        source = "opendive_mic" if echo_free else self.cfg["audio_source"] or "default"
        sink = "opendive_speaker" if echo_free else self.cfg["audio_sink"]
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.sink = sink
        self._start_speaker(run)
        gpu = CUDA if self.cfg["whisper_device"] == "cuda" else []
        ear = self._spawn(run, "voice", uv("voice.py", "faster-whisper", *gpu) + [
            self.cfg["whisper_model"], self.cfg["whisper_device"], self.cfg["language"], source,
            str(DATA_DIR), str(self.cfg["patience"])],
            stdout=subprocess.PIPE)
        for line in ear.stdout:
            if run != self.run:
                return
            self._event(json.loads(line))
        if run == self.run:
            self.stop()
            self.on_error(f"Voice stopped. See {STATE_DIR / 'voice.log'}")

    def _event(self, ev):
        if ev["event"] == "ready":
            self.device = ev["device"]
            self.on_state("on")
            if ev["why"]:
                self.on_error(f"Speech recognition is on the CPU, not the GPU: {ev['why']}")
        elif ev["event"] == "speech":
            self.hearing_since = time.monotonic()
            self.on_state("speech")
            self.hush()                 # let the user talk
        elif ev["event"] == "still":
            self.hearing_since = time.monotonic()
        else:
            self.on_state("on")
            text = ev["text"]
            if text and not self._is_echo(text):
                self.hush()
                self.on_text(text)
            self.hearing_since = 0.0
            held, self.held = self.held, []
            if not text:                # it was nothing: say what we held back
                for sentence in held:
                    self._say(sentence)

    def _is_echo(self, text):
        """Second line of defence: did we just say this ourselves?"""
        heard = words(text)
        recent = {w for t, s in self.said if time.monotonic() - t < 12 for w in words(s)}
        return len(heard) >= 3 and sum(w in recent for w in heard) / len(heard) >= 0.85

    def _start_speaker(self, run, greeting=""):
        voice, device = self.cfg["tts_voice"], self.cfg["pocket_device"]
        self.can_speak = False
        self.engine = engine_of(voice, device)
        proc = self._spawn(run, "speak", ["uv", "run", "--script", str(HERE / "speak.py"),
                                     voice, str(DATA_DIR), self.sink, device],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=self._mouth_events, args=(proc, greeting), daemon=True).start()

    def _mouth_events(self, proc, greeting):
        for line in proc.stdout:
            if self.procs.get("speak") is not proc:
                return
            ev = json.loads(line)
            self.can_speak = True
            if ev["why"]:
                self.on_error(f"Now using {ev['ready']}. {ev['why']}")
            self._say(greeting)
            greeting = ""
        if self.procs.get("speak") is proc:
            self.can_speak = False
            self.on_error(f"Talking back stopped. See {STATE_DIR / 'speak.log'}")

    # -- speaking ----------------------------------------------------------
    def _tell(self, **msg):
        p = self.procs.get("speak")
        if p and p.poll() is None:
            try:
                p.stdin.write(json.dumps(msg) + "\n")
                p.stdin.flush()
            except OSError:
                pass

    def feed(self, chunk, new=False, end=False):
        """Take streamed reply text and speak it a sentence at a time."""
        if new or end:
            rest, self.pending = self.pending, ""
            self._say(rest)
        self.pending += chunk
        while m := re.search(r"[.!?…]['\")]?\s", self.pending):
            head, self.pending = self.pending[:m.end()], self.pending[m.end():]
            self._say(head)

    def _say(self, text):
        text = text.strip()
        if text and self.on and self.can_speak and self.cfg["speak"]:
            if self.hearing():
                self.held.append(text)
                return
            self.said.append((time.monotonic(), text))
            self._tell(say=text)

    def change_voice(self):
        """Apply a new tts_voice or pocket_device from the settings."""
        if not self.on or "speak" not in self.procs:
            return                      # picked up when the mic is next turned on
        self.hush()
        hello = "Hi, this is how I sound now."
        if engine_of(self.cfg["tts_voice"], self.cfg["pocket_device"]) == self.engine:
            self._tell(voice=self.cfg["tts_voice"])
            self._say(hello)
            return
        # A different model: the old one must be gone before the new one loads.
        run, old = self.run, self.procs.pop("speak")
        self.can_speak = False

        def swap():
            old.terminate()
            try:
                old.wait(5)
            except subprocess.TimeoutExpired:
                old.kill()
                old.wait()
            try:
                if "speak" not in self.procs:
                    self._start_speaker(run, hello)
            except Stopped:
                pass
        threading.Thread(target=swap, daemon=True).start()

    def play_sample(self, voice):
        """Returns the player process."""
        self.hush()
        # With the mic on, go through the echo canceller so we don't hear ourselves.
        sink = self.sink if self.on else self.cfg["audio_sink"]
        return subprocess.Popen(["pw-play", *(["--target", sink] if sink else []),
                                 str(sample_file(voice))], stderr=subprocess.DEVNULL)

    def hush(self):
        self.pending = ""
        self._tell(stop=True)

    def stop(self):
        self.on = self.can_speak = False
        self.hearing_since = 0.0
        with self.lock:
            self.run += 1
            procs, self.procs = self.procs, {}
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
        self.on_state("off")
