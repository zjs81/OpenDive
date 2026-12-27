"""The Settings window. Every change applies and saves straight away."""
import json
import subprocess

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import hotkey  # noqa: E402
from .audio import sample_file  # noqa: E402
from .config import DEFAULTS  # noqa: E402

MODELS = {"haiku": "Haiku (fastest)", "sonnet": "Sonnet", "opus": "Opus", "fable": "Fable"}
EFFORTS = {"low": "Low (fastest)", "medium": "Medium", "high": "High (most careful)"}
ENGINES = {"pocket": "Pocket TTS (quickest to start)", "kokoro": "Kokoro (GPU)", "piper": "Piper (CPU)"}
VOICES = {
    "kokoro": {
        "af_heart": "Heart, American", "af_bella": "Bella, American", "af_nicole": "Nicole, American",
        "af_sarah": "Sarah, American", "af_nova": "Nova, American", "af_sky": "Sky, American",
        "am_michael": "Michael, American", "am_fenrir": "Fenrir, American", "am_puck": "Puck, American",
        "am_adam": "Adam, American", "bf_emma": "Emma, British", "bf_isabella": "Isabella, British",
        "bf_lily": "Lily, British", "bm_george": "George, British", "bm_fable": "Fable, British",
        "bm_daniel": "Daniel, British"},
    "pocket": {f"pocket:{n}": n.replace("_", " ").title() for n in (
        "alba", "anna", "azelma", "charles", "cosette", "eponine", "eve", "fantine", "george",
        "jane", "jean", "javert", "marius", "mary", "michael", "paul", "vera")},
    "piper": {
        "en_US-lessac-medium": "Lessac, American", "en_US-ryan-high": "Ryan, American",
        "en_US-amy-medium": "Amy, American", "en_US-joe-medium": "Joe, American",
        "en_GB-alan-medium": "Alan, British", "en_GB-cori-high": "Cori, British"},
}
WHISPER = {"turbo": "Turbo (recommended)", "large-v3": "Large (most accurate, slower)",
           "medium.en": "Medium, English", "small.en": "Small, English", "base.en": "Base, English (lightest)"}
LANGUAGES = {"en": "English", "auto": "Detect automatically", "es": "Spanish", "fr": "French",
             "de": "German", "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish",
             "uk": "Ukrainian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "hi": "Hindi"}
PATIENCE = {1.5: "Up to 1.5 seconds", 2.5: "Up to 2.5 seconds", 4.0: "Up to 4 seconds", 6.0: "Up to 6 seconds"}
DEVICES = {"cuda": "GPU", "cpu": "CPU"}
CODING = {"plan": "Only plan, change nothing", "acceptEdits": "Edit files, nothing riskier",
          "auto": "Work on its own"}
DETAIL = {1092: "Low (fastest)", 1366: "Normal", 1568: "High (small text)"}


def engine_name(voice):
    return "pocket" if voice.startswith("pocket:") else "piper" if "-" in voice else "kokoro"


def audio_nodes(kind):
    """{node name: description} for "Source" (microphones) or "Sink" (speakers)."""
    found = {"": "System default"}
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=3).stdout
        for obj in json.loads(out):
            p = (obj.get("info") or {}).get("props") or {}
            name = p.get("node.name", "")
            if p.get("media.class", "").startswith(f"Audio/{kind}") and not name.startswith("opendive"):
                found[name] = p.get("node.description") or name
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return found


class Settings(Gtk.Window):
    def __init__(self, cfg, on_setting, play_sample):
        super().__init__(title="OpenDive settings")
        self.cfg, self.on_setting, self.play_sample = cfg, on_setting, play_sample
        self.player = None
        self.connect("destroy", lambda *_: self._stop_sample())
        self.set_default_size(600, 720)
        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.add(self.scroller)
        self.connect("key-press-event", self._key)
        self.capturing = None
        self.build()

    def build(self):
        self._stop_sample()
        if old := self.scroller.get_child():
            old.destroy()
        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=24)
        c = self.cfg

        self.section("Voice")
        self.engine = self.combo(ENGINES, engine_name(c["tts_voice"]), self._engine_picked)
        self.row("Voice model", self.engine, "Only the one you pick is loaded")
        self.voice = Gtk.ComboBoxText()
        self.play = Gtk.Button()
        self.play.connect("clicked", self._toggle_sample)
        self._fill_voices()
        self._show_play()
        self.voice.connect("changed", self._voice_picked)
        both = Gtk.Box(spacing=6)
        both.pack_start(self.voice, True, True, 0)
        both.pack_start(self.play, False, False, 0)
        self.row("Voice", both, "Press play to hear a sample")
        self.row("Run Pocket on the", self.setting_combo("pocket_device", DEVICES), "The GPU starts speaking sooner")
        self.row("Talk back", self.switch("speak"), "Read replies aloud while the mic is on")
        self.row("Speaker", self.setting_combo("audio_sink", audio_nodes("Sink")))

        self.section("Listening")
        self.row("Microphone", self.setting_combo("audio_source", audio_nodes("Source")))
        self.row("If I pause mid-sentence, wait", self.setting_combo("patience", PATIENCE), "Finished sentences are answered sooner")
        self.row("Speech recognition", self.setting_combo("whisper_model", WHISPER))
        self.row("Run recognition on the", self.setting_combo("whisper_device", DEVICES), "The CPU is much slower with Turbo or Large")
        self.row("Language you speak", self.setting_combo("language", LANGUAGES), "The voices above are English only")

        self.section("Claude")
        self.row("Model", self.setting_combo("model", MODELS))
        self.row("Effort", self.setting_combo("effort", EFFORTS))
        self.row("Screenshot detail", self.setting_combo("max_edge", DETAIL), "Higher reads small text better but uses more of your plan")
        self.row("Coding agents may", self.setting_combo("coding_permission_mode", CODING), "You're always asked before one starts")

        self.section("Control")
        self.shortcut = Gtk.Button()
        self.shortcut.connect("clicked", self._capture)
        self._show_shortcut()
        self.row("Shortcut to open OpenDive", self.shortcut, "Click, then press keys. Backspace removes it")
        self.row("Pause between actions", self.spin("action_delay_ms", 0, 1000, 10), "Milliseconds. Raise it if an app can't keep up")
        self.row("Claude Code command", self.entry("claude"), "Used from the next new conversation")

        reset = Gtk.Button(label="Reset to defaults", halign=Gtk.Align.START, margin_top=18)
        reset.connect("clicked", self._reset)
        self.page.pack_start(reset, False, False, 0)
        self.scroller.add(self.page)
        self.scroller.show_all()

    # -- layout --------------------------------------------------------------
    def section(self, title):
        first = not self.page.get_children()
        lab = Gtk.Label(xalign=0, margin_top=0 if first else 20, margin_bottom=2)
        lab.set_markup(f"<b><big>{title}</big></b>")
        self.page.pack_start(lab, False, False, 0)

    def row(self, title, control, note=""):
        box = Gtk.Box(spacing=16)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        name = Gtk.Label(label=title, xalign=0)
        name.set_mnemonic_widget(control)
        text.add(name)
        if note:
            sub = Gtk.Label(xalign=0, wrap=True, max_width_chars=38)
            sub.set_markup(f"<small>{GLib.markup_escape_text(note)}</small>")
            sub.get_style_context().add_class("dim-label")
            text.add(sub)
        control.set_valign(Gtk.Align.CENTER)
        if not isinstance(control, Gtk.Switch):
            control.set_size_request(250, -1)
        box.pack_start(text, True, True, 0)
        box.pack_end(control, False, False, 0)
        self.page.pack_start(box, False, False, 0)

    # -- controls --------------------------------------------------------------
    @staticmethod
    def fill(combo, choices, current):
        combo.remove_all()
        for value, label in choices.items():
            combo.append(str(value), label)
        if str(current) not in map(str, choices):
            combo.append(str(current), str(current))      # a custom value from config.json
        combo.set_active_id(str(current))
        for cell in combo.get_cells():
            cell.set_property("ellipsize", 3)
            cell.set_property("max-width-chars", 28)

    def combo(self, choices, current, on_pick):
        box = Gtk.ComboBoxText()
        self.fill(box, choices, current)
        box.connect("changed", lambda b: b.get_active_id() is not None and on_pick(b.get_active_id()))
        # Scrolling the page must not change whatever is under the pointer.
        box.connect("scroll-event", lambda b, _e: b.stop_emission_by_name("scroll-event"))
        return box

    def setting_combo(self, key, choices):
        cast = type(DEFAULTS[key])
        return self.combo(choices, self.cfg[key], lambda v: self.on_setting(key, cast(v)))

    def switch(self, key):
        s = Gtk.Switch(active=self.cfg[key])
        s.connect("notify::active", lambda w, _p: self.on_setting(key, w.get_active()))
        return s

    def spin(self, key, low, high, step):
        s = Gtk.SpinButton.new_with_range(low, high, step)
        s.set_value(self.cfg[key])
        s.connect("value-changed", lambda w: self.on_setting(key, w.get_value_as_int()))
        s.connect("scroll-event", lambda w, _e: w.stop_emission_by_name("scroll-event"))
        return s

    def entry(self, key):
        e = Gtk.Entry(text=self.cfg[key])

        def commit(*_):
            text = e.get_text().strip()
            if text and text != self.cfg[key]:
                self.on_setting(key, text)
        e.connect("activate", commit)
        e.connect("focus-out-event", lambda *_: commit())
        return e

    # -- voice -------------------------------------------------------------------
    def _fill_voices(self):
        self.fill(self.voice, VOICES[engine_name(self.cfg["tts_voice"])], self.cfg["tts_voice"])

    def _engine_picked(self, engine):
        if engine != engine_name(self.cfg["tts_voice"]):
            self.on_setting("tts_voice", next(iter(VOICES[engine])))
            self._fill_voices()
            self._stop_sample()
            self._show_play()

    def _voice_picked(self, box):
        voice = box.get_active_id()
        if voice and voice != self.cfg["tts_voice"]:
            self.on_setting("tts_voice", voice)
            self._stop_sample()
            self._show_play()

    def _toggle_sample(self, _b):
        if self.player:
            self._stop_sample()
        else:
            try:
                self.player = self.play_sample(self.cfg["tts_voice"])
                GLib.timeout_add(100, self._watch_sample, self.player)
            except OSError:
                self.player = None
        self._show_play()

    def _watch_sample(self, player):
        if player is self.player and player.poll() is not None:
            self.player = None
            self._show_play()
        return player is self.player

    def _stop_sample(self):
        player, self.player = self.player, None
        if player:
            player.terminate()
            player.wait()

    def _show_play(self):
        icon, tip = (("media-playback-stop-symbolic", "Stop") if self.player
                     else ("media-playback-start-symbolic", "Play a sample"))
        self.play.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        self.play.set_tooltip_text(tip)
        self.play.get_accessible().set_name(tip)
        self.play.set_sensitive(sample_file(self.cfg["tts_voice"]).exists())

    # -- shortcut ------------------------------------------------------------------
    def _show_shortcut(self):
        key = hotkey.get()
        self.shortcut.set_label(Gtk.accelerator_get_label(*Gtk.accelerator_parse(key)) if key else "Not set")

    def _capture(self, _b):
        self.capturing = True
        self.shortcut.set_label("Press the keys")

    def _key(self, _w, ev):
        if not self.capturing:
            return False
        # X reports Super as "Mod4"; ask the keymap which real modifiers are held.
        keymap = Gdk.Keymap.get_for_display(self.get_display())
        mods = keymap.add_virtual_modifiers(ev.state) & Gtk.accelerator_get_default_mod_mask()
        strong = mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK
                         | Gdk.ModifierType.SUPER_MASK)
        if ev.keyval == Gdk.KEY_BackSpace and not mods:
            hotkey.put("")
        elif ev.keyval != Gdk.KEY_Escape:
            key = Gdk.keyval_to_lower(ev.keyval)
            if not Gtk.accelerator_valid(key, mods):
                return True                       # still only modifiers held
            if not strong and not Gdk.KEY_F1 <= key <= Gdk.KEY_F35:
                self.shortcut.set_label("Add Ctrl, Alt or Super")
                return True
            hotkey.put(Gtk.accelerator_name(key, mods))
        self.capturing = None
        self._show_shortcut()
        return True

    def _reset(self, _b):
        ask = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                text="Reset every setting to its default?",
                                secondary_text="Your shortcut is kept.")
        ask.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Reset", Gtk.ResponseType.OK)
        ok = ask.run() == Gtk.ResponseType.OK
        ask.destroy()
        if ok:
            for key, value in DEFAULTS.items():
                if self.cfg[key] != value:
                    self.on_setting(key, value)
            self.build()
