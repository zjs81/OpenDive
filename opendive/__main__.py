import argparse
import os
import socket
import sys


def send(cmd):
    from .config import CTL_SOCK
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(CTL_SOCK))
            s.sendall(cmd.encode())
        return True
    except OSError:
        return False


p = argparse.ArgumentParser(prog="opendive", description="Claude Code, live on your desktop")
p.add_argument("command", nargs="?", default="toggle",
               choices=["toggle", "stop", "quit", "install-hotkey", "remove-hotkey", "install-app", "remove-app"])
p.add_argument("--key", default="<Control><Alt>space", help="for install-hotkey")
a = p.parse_args()

if a.command == "install-hotkey":
    from .hotkey import put
    put(a.key)
    print(f"Hotkey set to {a.key}")
elif a.command == "remove-hotkey":
    from .hotkey import put
    put("")
    print("Hotkey removed")
elif a.command == "install-app":
    from .launcher import install
    install()
    print("OpenDive is in your app list")
elif a.command == "remove-app":
    from .launcher import remove
    remove()
    print("OpenDive removed from your app list")
elif not send(a.command):
    if a.command != "toggle":
        sys.exit("OpenDive is not running")
    import gi
    try:
        gi.require_foreign("cairo")
    except ImportError:
        sys.exit("OpenDive needs one more package: sudo apt install python3-gi-cairo")
    os.environ["GDK_BACKEND"] = "x11"   # see ui.py
    from gi.repository import GLib
    # Before GTK loads: this ties our windows to the launcher entry and its icon.
    GLib.set_prgname("opendive")
    GLib.set_application_name("OpenDive")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk
    Gdk.set_program_class("opendive")
    from .app import main
    main()
