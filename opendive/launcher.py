"""Adds OpenDive, with its icon, to the desktop's app list."""
import shutil
from pathlib import Path

from .config import HOME
from .hotkey import LAUNCHER

ICON = Path(__file__).with_name("opendive.svg")
SHARE = HOME / ".local/share"
ENTRY = SHARE / "applications/opendive.desktop"
ICON_TO = SHARE / "icons/hicolor/scalable/apps/opendive.svg"


def install():
    for p in (ENTRY, ICON_TO):
        p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, ICON_TO)
    ENTRY.write_text(f"""[Desktop Entry]
Type=Application
Name=OpenDive
Comment=Talk to Claude while it works on your desktop
Exec="{LAUNCHER}"
Icon=opendive
Terminal=false
Categories=Utility;
Keywords=Claude;AI;voice;assistant;
StartupWMClass=opendive
""")


def remove():
    ENTRY.unlink(missing_ok=True)
    ICON_TO.unlink(missing_ok=True)
