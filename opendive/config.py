"""Paths and user settings (~/.config/opendive/config.json)."""
import json
import os
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "opendive"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "opendive"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "opendive"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or STATE_DIR) / "opendive"
CTL_SOCK = RUNTIME_DIR / "ctl.sock"
MCP_SOCK = RUNTIME_DIR / "mcp.sock"

DEFAULTS = {
    "claude": "claude",           # path to the Claude Code CLI
    "model": "sonnet",            # any alias or id `claude --model` accepts
    "effort": "low",              # low keeps the click loop quick
    "max_edge": 1366,             # longest side of the screenshots Claude sees
    "action_delay_ms": 30,        # pause between actions in one batch
    "coding_permission_mode": "acceptEdits",  # for delegated coding tasks
    "whisper_model": "turbo",     # any faster-whisper model name
    "whisper_device": "cuda",     # falls back to cpu, and says so
    "language": "en",
    "patience": 2.5,              # longest pause, in seconds, before you count as finished
    "speak": True,                # talk back while the mic is on
    "tts_voice": "af_heart",      # Kokoro; or pocket:alba, or Piper's en_US-lessac-medium
    "pocket_device": "cuda",      # where Pocket voices run: cuda or cpu
    "audio_source": "",           # PipeWire node names; empty means system default
    "audio_sink": "",
}


def load():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads((CONFIG_DIR / "config.json").read_text()))
    except FileNotFoundError:
        pass
    return cfg


def save(**changes):
    """Merge changes into the user's config file, leaving defaults out of it."""
    path = CONFIG_DIR / "config.json"
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        data = {}
    data.update(changes)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def make_dirs():
    for d in (STATE_DIR, RUNTIME_DIR):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
