"""The global shortcut, stored as a GNOME custom keybinding."""
from pathlib import Path

from gi.repository import Gio

LAUNCHER = Path(__file__).resolve().parent.parent / "opendive.sh"
KEYS = "org.gnome.settings-daemon.plugins.media-keys"
KEY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/opendive/"


def _entry():
    return Gio.Settings.new_with_path(KEYS + ".custom-keybinding", KEY_PATH)


def get():
    if KEY_PATH in Gio.Settings.new(KEYS).get_strv("custom-keybindings"):
        return _entry().get_string("binding")
    return ""


def put(binding):
    """Set the shortcut, or remove it with an empty string."""
    root = Gio.Settings.new(KEYS)
    paths = [p for p in root.get_strv("custom-keybindings") if p != KEY_PATH]
    if binding:
        entry = _entry()
        entry.set_string("name", "OpenDive")
        entry.set_string("command", f'"{LAUNCHER}"')
        entry.set_string("binding", binding)
        paths.append(KEY_PATH)
    root.set_strv("custom-keybindings", paths)
    Gio.Settings.sync()
