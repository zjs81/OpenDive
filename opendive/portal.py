"""Screen capture and input injection through xdg-desktop-portal.

One RemoteDesktop session carries the PipeWire screen stream and the virtual
input devices. Claude acts through a virtual touchscreen, which leaves the
user's mouse pointer where it is; the pointer is only used on request. GNOME asks the user for consent the first time and
shows its own sharing indicator, which can end the session at any moment.
"""
import os
import secrets
import threading
import time

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gdk, Gio, GLib, Gst, GstApp, GstVideo  # noqa: E402,F401
from PIL import Image  # noqa: E402

from .config import STATE_DIR  # noqa: E402

BUS = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
RD = "org.freedesktop.portal.RemoteDesktop"
SC = "org.freedesktop.portal.ScreenCast"
TOKEN_FILE = STATE_DIR / "restore_token_touch"
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
RAW_MODES = {"BGRx": "BGRX", "BGRA": "BGRX", "RGBx": "RGBX", "RGBA": "RGBX"}


class PortalError(RuntimeError):
    pass


class Portal:
    """Blocking API. Call from worker threads while a GLib main loop runs."""

    def __init__(self, on_closed=lambda: None):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.on_closed = on_closed
        self.session = None
        self.pipeline = None
        self.node = None
        self.size = (0, 0)       # logical size: the space input coordinates use
        self.position = (0, 0)
        self.last_frame = 0.0
        self.last_sent = 0.0     # when we last injected any input
        self._lock = threading.Lock()

    # -- session ---------------------------------------------------------
    def _call(self, iface, method, args, reply=None):
        return self.bus.call_sync(
            BUS, PATH, iface, method, args,
            GLib.VariantType(reply) if reply else None,
            Gio.DBusCallFlags.NONE, 10_000, None)

    def _request(self, iface, method, sig, args, options, timeout=180):
        """Call a portal method and wait for its Request's Response signal."""
        token = "sd" + secrets.token_hex(8)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"{PATH.replace('/desktop', '/desktop/request')}/{sender}/{token}"
        done, result = threading.Event(), {}

        def on_response(_c, _s, _p, _i, _n, params):
            result["code"], result["data"] = params.unpack()
            done.set()

        sub = self.bus.signal_subscribe(
            BUS, "org.freedesktop.portal.Request", "Response", path, None,
            Gio.DBusSignalFlags.NONE, on_response)
        try:
            options = {**options, "handle_token": GLib.Variant("s", token)}
            self._call(iface, method, GLib.Variant(sig, (*args, options)))
            if not done.wait(timeout):
                raise PortalError(f"{method} timed out waiting for the desktop dialog")
        finally:
            self.bus.signal_unsubscribe(sub)
        if result["code"] != 0:
            raise PortalError("Screen control was not allowed in the desktop dialog"
                              if result["code"] == 1 else f"{method} failed")
        return result["data"]

    def connect(self):
        with self._lock:
            if self.session:
                return
            try:
                self._connect()
            except GLib.Error as e:
                self.close()
                raise PortalError(e.message) from e
            except Exception:
                self.close()
                raise

    def _connect(self):
        V = GLib.Variant
        data = self._request(RD, "CreateSession", "(a{sv})", (), {
            "session_handle_token": V("s", "sd" + secrets.token_hex(8))})
        self.session = data["session_handle"]
        self.bus.signal_subscribe(
            BUS, "org.freedesktop.portal.Session", "Closed", self.session, None,
            Gio.DBusSignalFlags.NONE, self._closed)

        opts = {"types": V("u", 7), "persist_mode": V("u", 2)}  # keyboard|pointer|touch
        if TOKEN_FILE.exists():
            opts["restore_token"] = V("s", TOKEN_FILE.read_text())
        self._request(RD, "SelectDevices", "(oa{sv})", (self.session,), opts)
        self._request(SC, "SelectSources", "(oa{sv})", (self.session,), {
            "types": V("u", 1), "multiple": V("b", False), "cursor_mode": V("u", 2)})
        data = self._request(RD, "Start", "(osa{sv})", (self.session, ""), {})

        if data.get("devices", 0) & 5 != 5:
            raise PortalError("Turn on 'Allow Remote Interaction' in the sharing dialog")
        if not data.get("streams"):
            raise PortalError("No screen was shared")
        if data.get("restore_token"):
            TOKEN_FILE.touch(mode=0o600)
            TOKEN_FILE.write_text(data["restore_token"])
        self.node, props = data["streams"][0]
        self.size = props.get("size", (0, 0))
        self.position = props.get("position", (0, 0))
        self._start_stream()
        self._wake_touch()

    def _wake_touch(self):
        """The touchscreen appears on first use and apps miss that first tap,
        so spend it on the bottom-right corner pixel."""
        self.touch(self.size[0] - 1, self.size[1] - 1)
        self.touch_up()
        time.sleep(0.4)

    def _start_stream(self):
        reply, fds = self.bus.call_with_unix_fd_list_sync(
            BUS, PATH, SC, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})),
            GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, 10_000, None, None)
        fd = fds.get(reply.unpack()[0])
        Gst.init(None)
        # Frames stay unconverted; only the few Claude looks at are decoded.
        self.pipeline = Gst.parse_launch(
            f"pipewiresrc fd={fd} path={self.node} always-copy=true ! "
            "video/x-raw,format=(string){BGRx,BGRA,RGBx,RGBA} ! "
            "appsink name=sink max-buffers=1 drop=true sync=false emit-signals=true")
        self.sink = self.pipeline.get_by_name("sink")
        self.sink.connect("new-sample", self._on_sample)
        self.sample = None
        self.pipeline.set_state(Gst.State.PLAYING)
        deadline = time.monotonic() + 8
        while self.sample is None:
            if time.monotonic() > deadline:
                raise PortalError("The screen stream produced no frames")
            time.sleep(0.02)
        if not self.size[0]:
            self.size = self.screenshot().size

    def _on_sample(self, sink):
        self.sample = sink.emit("pull-sample")
        self.last_frame = time.monotonic()
        return Gst.FlowReturn.OK

    def _closed(self, *_):
        self.session = None
        self.close()
        self.on_closed()

    def close(self):
        if self.pipeline:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        session, self.session = self.session, None
        if session:
            try:
                self.bus.call_sync(BUS, session, "org.freedesktop.portal.Session",
                                   "Close", None, None, 0, 2000, None)
            except GLib.Error:
                pass

    # -- screen ----------------------------------------------------------
    def screenshot(self):
        sample = self.sample
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buf = sample.get_buffer()
        meta = GstVideo.buffer_get_video_meta(buf)
        stride = meta.stride[0] if meta else info.stride[0]
        ok, m = buf.map(Gst.MapFlags.READ)
        if not ok:
            raise PortalError("Could not read the screen")
        try:
            return Image.frombuffer("RGB", (info.width, info.height), bytes(m.data),
                                    "raw", RAW_MODES[info.finfo.name], stride, 1)
        finally:
            buf.unmap(m)

    def settle(self, quiet=0.08, minimum=0.12, limit=0.9):
        """Wait until the screen stops changing, within reason."""
        start = time.monotonic()
        while (now := time.monotonic()) - start < limit:
            if now - start >= minimum and now - self.last_frame >= quiet:
                return
            time.sleep(0.02)

    # -- input -----------------------------------------------------------
    def _notify(self, method, sig, *args):
        if not self.session:
            raise PortalError("Screen control is not connected")
        self._call(RD, method, GLib.Variant(f"(oa{{sv}}{sig})", (self.session, {}, *args)))
        self.last_sent = time.monotonic()

    def move(self, x, y):
        self._notify("NotifyPointerMotionAbsolute", "udd", self.node, float(x), float(y))

    def nudge(self, dx):
        self._notify("NotifyPointerMotion", "dd", float(dx), 0.0)

    def button(self, name, down):
        self._notify("NotifyPointerButton", "iu", BUTTONS[name], int(down))

    def touch(self, x, y, moving=False):
        self._notify("NotifyTouchMotion" if moving else "NotifyTouchDown", "uudd",
                     self.node, 0, float(x), float(y))

    def touch_up(self):
        self._notify("NotifyTouchUp", "u", 0)

    def scroll(self, dx, dy):
        for axis, steps in ((0, dy), (1, dx)):
            if steps:
                self._notify("NotifyPointerAxisDiscrete", "ui", axis, int(steps))

    def keysym(self, sym, down):
        self._notify("NotifyKeyboardKeysym", "iu", sym, int(down))

    def user_active(self):
        """Did the user touch the mouse or keyboard in the last half second?"""
        idle = self.idle_seconds()
        return idle < 0.5 and time.monotonic() - idle > self.last_sent + 0.05

    def idle_seconds(self):
        """Seconds since the last input event of any kind (ours included)."""
        r = self.bus.call_sync(
            "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
            "org.gnome.Mutter.IdleMonitor", "GetIdletime", None,
            GLib.VariantType("(t)"), 0, 1000, None)
        return r.unpack()[0] / 1000
