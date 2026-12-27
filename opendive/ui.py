"""The floating bar and the click-through annotation overlay (GTK 3).

Runs through XWayland on purpose: native Wayland windows on GNOME cannot place
themselves, stay on top, or let clicks through.
"""
import math
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from .settings import EFFORTS, MODELS, Settings  # noqa: E402

CSS = b"""
window.bar { background: transparent; }
.panel { background: #0b2b33; border: 1px solid #1f5560; border-radius: 16px; padding: 8px 10px; }
.panel label { color: #e6f1ee; font-size: 14px; }
.panel .status { color: #7fd1c7; font-size: 12px; }
.panel .error { color: #ffb29b; }
.panel entry { background: transparent; border: none; box-shadow: none; color: #ffffff;
  caret-color: #ffd166; font-size: 15px; min-height: 32px; }
.panel entry:focus { box-shadow: inset 0 -2px #7fd1c7; }
.panel button { background: #16414b; color: #e6f1ee; border: none; box-shadow: none;
  text-shadow: none; border-radius: 9px; padding: 5px 11px; min-height: 22px; }
.panel button:hover { background: #22606d; }
.panel button:focus { outline: 2px solid #ffd166; }
.panel button.live { background: #ffd166; color: #14282c; }
.panel button.stop { background: #ff7a59; color: #2a0f07; }
.panel button.live label { color: #14282c; }
.panel button.stop label { color: #2a0f07; }
.panel .card { background: #123a43; border-radius: 10px; padding: 10px; }
"""
WIDTH = 560


def on_main(fn):
    """Make a UI method callable from any thread."""
    def wrapped(*args):
        GLib.idle_add(lambda: fn(*args) and False)
    return wrapped


INK = (0.04, 0.17, 0.2)


class Overlay(Gtk.Window):
    """Draws over everything. Only its small X button accepts clicks."""

    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.shapes = []
        self.close_at = None
        self.kx = self.ky = 1.0
        self.size = (1, 1)
        self.set_app_paintable(True)
        self.composited = self.get_screen().is_composited()
        if visual := self.get_screen().get_rgba_visual():
            self.set_visual(visual)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", lambda _w, cr: self.paint(cr) or True)
        self.connect("button-press-event", lambda *_: self.set_shapes([]) or True)
        self._shape_input()

    def place(self, geo, size):
        """Cover monitor `geo`; `size` is the coordinate space shapes use."""
        self.move(geo.x, geo.y)
        self.resize(geo.width, geo.height)
        self.size = size
        self.kx, self.ky = geo.width / size[0], geo.height / size[1]

    def set_shapes(self, shapes, add=False):
        self.shapes = self.shapes + shapes if add else shapes
        self.close_at = None
        if self.shapes:
            # Top-left of everything drawn, kept on screen.
            self.close_at = (max(16, min(self._left_top(s)[0] for s in self.shapes) - 14),
                             max(16, min(self._left_top(s)[1] for s in self.shapes) - 14))
        self._shape_input()
        self.refresh()

    @staticmethod
    def _left_top(s):
        if s["kind"] == "circle":
            return s["x"] - s["r"], s["y"] - s["r"]
        pts = s.get("points") or [(s["x"], s["y"]), (s.get("x2", s["x"]), s.get("y2", s["y"]))]
        return min(p[0] for p in pts), min(p[1] for p in pts)

    def _shape_input(self):
        region = cairo.Region()
        if self.close_at:
            x, y = self.close_at[0] * self.kx, self.close_at[1] * self.ky
            region = cairo.Region(cairo.RectangleInt(int(x - 13), int(y - 13), 26, 26))
        self.input_shape_combine_region(region)

    def refresh(self):
        if self.shapes and self.composited:
            self.show()
            self.queue_draw()
        else:
            self.hide()

    # -- painting ----------------------------------------------------------
    def paint(self, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        cr.scale(self.kx, self.ky)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        for s in self.shapes:
            cr.new_path()
            self._shape(cr, s)
        if self.close_at:
            x, y = self.close_at
            cr.new_path()
            cr.arc(x, y, 11, 0, 2 * math.pi)
            cr.set_source_rgba(*INK, 0.95)
            cr.fill()
            for d in (1, -1):
                cr.move_to(x - 4, y - 4 * d)
                cr.line_to(x + 4, y + 4 * d)
            cr.set_source_rgb(1, 1, 1)
            cr.set_line_width(2)
            cr.stroke()

    def _shape(self, cr, s):
        x, y, kind, w = s["x"], s["y"], s["kind"], s["thickness"]
        if kind == "text":
            return self._text(cr, s, x, y)
        label = (x, y)
        if kind == "circle":
            cr.arc(x, y, s["r"], 0, 2 * math.pi)
            label = (x + s["r"] + 12, y - s["size"])
        elif kind in ("box", "highlight"):
            cr.rectangle(x, y, s["x2"] - x, s["y2"] - y)
            label = (min(x, s["x2"]), max(y, s["y2"]) + 10)
        elif kind in ("line", "arrow"):
            x2, y2 = s["x2"], s["y2"]
            cr.move_to(x, y)
            cr.line_to(x2, y2)
            if kind == "arrow":
                a, head = math.atan2(y2 - y, x2 - x), 12 + w * 2
                for d in (2.6, -2.6):
                    cr.move_to(x2, y2)
                    cr.line_to(x2 + head * math.cos(a + d), y2 + head * math.sin(a + d))
            label = (x + 8, y + 10)
        elif kind == "path":
            self._smooth(cr, s["points"], s.get("closed"))
            label = (x + 8, y + 10)
        if kind == "highlight":
            cr.set_source_rgba(*s["rgb"], 0.35)
            cr.fill()
        else:
            if s.get("fill"):
                cr.set_source_rgba(*s["rgb"], 0.22)
                cr.fill_preserve()
            for width, rgba in ((w + 3, (*INK, 0.55)), (w, (*s["rgb"], 1))):
                cr.set_line_width(width)
                cr.set_source_rgba(*rgba)
                cr.stroke_preserve()
            cr.new_path()
        if s.get("text"):
            self._text(cr, s, *label)

    @staticmethod
    def _smooth(cr, pts, closed):
        """Catmull-Rom curve through every point."""
        n = len(pts)
        at = (lambda i: pts[i % n]) if closed else (lambda i: pts[max(0, min(n - 1, i))])
        cr.move_to(*pts[0])
        for i in range(n if closed else n - 1):
            p0, p1, p2, p3 = at(i - 1), at(i), at(i + 1), at(i + 2)
            cr.curve_to(p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6,
                        p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6, *p2)
        if closed:
            cr.close_path()

    def _text(self, cr, s, x, y):
        layout = PangoCairo.create_layout(cr)
        font = Pango.FontDescription("Sans Bold")
        font.set_absolute_size(s["size"] * Pango.SCALE)
        layout.set_font_description(font)
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        layout.set_width(int(s["max_width"] * Pango.SCALE))
        layout.set_text(s["text"], -1)
        w, h = layout.get_pixel_size()
        pad = s["size"] * 0.45
        x = max(pad, min(x, self.size[0] - w - pad))      # keep it on screen
        y = max(pad, min(y, self.size[1] - h - pad))
        if not s.get("plain"):
            dark = sum(s["rgb"]) < 1.2
            r, box = pad, (x - pad, y - pad, w + 2 * pad, h + 2 * pad)
            cr.new_path()
            for cx, cy, a in ((box[0] + box[2] - r, box[1] + r, -90), (box[0] + box[2] - r, box[1] + box[3] - r, 0),
                              (box[0] + r, box[1] + box[3] - r, 90), (box[0] + r, box[1] + r, 180)):
                cr.arc(cx, cy, r, math.radians(a), math.radians(a + 90))
            cr.close_path()
            cr.set_source_rgba(*((1, 1, 1) if dark else INK), 0.93)
            cr.fill()
        cr.move_to(x, y)
        cr.set_source_rgb(*s["rgb"])
        PangoCairo.show_layout(cr, layout)
        cr.new_path()


class Cursor(Gtk.Window):
    """Claude's own pointer: a small click-through window that glides around."""
    BOX, TIP = 56, 14          # window size, and where the arrow tip sits in it

    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_app_paintable(True)
        if visual := self.get_screen().get_rgba_visual():
            self.set_visual(visual)
        self.set_default_size(self.BOX, self.BOX)
        self.connect("draw", lambda _w, cr: self.paint(cr) or True)
        # Set on the widget, not its GdkWindow: GTK would reset the latter on map.
        self.input_shape_combine_region(cairo.Region())
        self.at = None
        self.pressed = False
        self.anim = 0

    def put(self, x, y):
        self.at = (x, y)
        self.move(round(x - self.TIP), round(y - self.TIP))
        if not self.is_visible():
            self.show()

    def glide(self, x, y, seconds):
        self.anim += 1
        me, start, t0 = self.anim, self.at or (x, y), time.monotonic()

        def step():
            if me != self.anim:
                return False
            t = min(1, (time.monotonic() - t0) / max(seconds, 0.001))
            e = 1 - (1 - t) ** 3
            self.put(start[0] + (x - start[0]) * e, start[1] + (y - start[1]) * e)
            return t < 1
        if step():
            GLib.timeout_add(12, step)

    def paint(self, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        t = self.TIP
        if self.pressed:
            cr.arc(t, t, 12, 0, 2 * math.pi)
            cr.set_source_rgba(1, 0.82, 0.4, 0.75)
            cr.fill()
        for i, (dx, dy) in enumerate(((0, 0), (0, 29), (7.5, 22.5), (12.5, 33), (17.5, 30.5),
                                      (12.5, 20.5), (22, 20))):
            (cr.line_to if i else cr.move_to)(t + dx, t + dy)
        cr.close_path()
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(4)
        cr.stroke_preserve()
        cr.set_source_rgb(0.05, 0.6, 0.57)
        cr.fill()


class Probe(Gtk.Window):
    """Finds the user's mouse. Wayland hides its position from apps, except over
    their own windows, so put an invisible one under it for a few milliseconds."""

    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_app_paintable(True)
        if visual := self.get_screen().get_rgba_visual():
            self.set_visual(visual)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self._clear)
        # Not enter events: the first of those reports a stale position.
        self.connect("motion-notify-event", self._moved)
        self.at = None

    @staticmethod
    def _clear(_w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        return True

    def _moved(self, _w, ev):
        self.at = (ev.x_root, ev.y_root)

    def open(self, geo):
        self.at = None
        self.move(geo.x, geo.y)
        self.resize(geo.width, geo.height)
        self.show()


class Bar(Gtk.Window):
    def __init__(self, on_submit, on_stop, on_mic, on_new, on_quit,
                 cfg, on_setting):
        super().__init__(title="OpenDive")
        self.on_submit, self.on_stop = on_submit, on_stop
        self.overlay = Overlay()
        self.cursor = Cursor()
        self.probe = Probe()
        self.geo = None
        self.focused = False       # read from worker threads
        self.in_settings = False
        self.last_key = 0.0
        self.is_busy = False
        self.pending = None
        self.reply = ""

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.get_style_context().add_class("bar")
        if visual := self.get_screen().get_rgba_visual():
            self.set_visual(visual)
        for setter in (self.set_keep_above, self.set_skip_taskbar_hint, self.set_skip_pager_hint):
            setter(True)
        self.set_decorated(False)
        self.set_resizable(False)
        self.stick()

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        panel.get_style_context().add_class("panel")
        panel.set_size_request(WIDTH, -1)
        self.add(panel)

        row = Gtk.Box(spacing=6)
        self.entry = Gtk.Entry(placeholder_text="What should I do?", hexpand=True)
        self.entry.connect("activate", self._submit)
        self.entry.connect("changed", self._typed)
        self.mic = self._button("Mic", lambda *_: on_mic(), "Listen with the microphone")
        self.stop = self._button("Stop", lambda *_: on_stop(), "Stop the current task")
        self.stop.get_style_context().add_class("stop")
        more = self._button("More", self._open_menu)
        self.actions = (("Settings", self.open_settings), ("New conversation", on_new),
                        ("Hide", self.hide), ("Quit", on_quit))
        self.cfg, self.on_setting, self.settings = cfg, on_setting, None
        for w in (self.entry, self.stop, self.mic, more):
            row.pack_start(w, w is self.entry, w is self.entry, 0)
        panel.pack_start(row, False, False, 0)

        self.status_label = self._label("status")
        self.text_label = self._label()
        panel.pack_start(self.status_label, False, False, 0)
        panel.pack_start(self.text_label, False, False, 0)

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.card.get_style_context().add_class("card")
        self.question = self._label()
        self.question.set_selectable(True)
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        buttons.add(self._button("Don't allow", lambda *_: self._answer(False)))
        allow = self._button("Allow", lambda *_: self._answer(True))
        allow.get_style_context().add_class("live")
        buttons.add(allow)
        self.card.add(self.question)
        self.card.add(buttons)
        panel.pack_start(self.card, False, False, 0)

        panel.show_all()
        for w in (self.stop, self.status_label, self.text_label, self.card):
            w.set_no_show_all(True)
            w.hide()
        self.connect("key-press-event", self._key)
        self.connect("notify::is-active", self._focus_changed)
        self.connect("delete-event", lambda *_: self.hide() or True)
        self.connect("button-press-event", self._drag)
        self._place()

    # -- construction helpers ---------------------------------------------
    @staticmethod
    def _button(label, fn, tip=None):
        b = Gtk.Button(label=label)
        b.set_tooltip_text(tip)
        b.connect("clicked", fn)
        return b

    @staticmethod
    def _label(cls=None):
        lab = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        lab.set_line_wrap_mode(2)
        if cls:
            lab.get_style_context().add_class(cls)
        return lab

    def _open_menu(self, button):
        """Just the things you change often. Built fresh, so it matches Settings."""
        menu = Gtk.Menu()
        for key, label, choices in (("model", "Model", MODELS), ("effort", "Effort", EFFORTS)):
            menu.append(self._choice_menu(label, choices, self.cfg[key],
                                          lambda v, k=key: self._changed(k, v)))
        speak = Gtk.CheckMenuItem(label="Talk back", active=self.cfg["speak"])
        speak.connect("toggled", lambda i: self._changed("speak", i.get_active()))
        menu.append(speak)
        menu.append(Gtk.SeparatorMenuItem())
        for label, fn in self.actions:
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda _i, f=fn: f())
            menu.append(item)
        menu.show_all()
        self.menu = menu               # keep it alive while it is open
        menu.popup_at_widget(button, Gdk.Gravity.SOUTH_EAST, Gdk.Gravity.NORTH_EAST, None)

    def _changed(self, key, value):
        self.on_setting(key, value)
        if self.settings:
            self.settings.build()

    def open_settings(self):
        if not self.settings:
            self.settings = Settings(self.cfg, self.on_setting, self.play_sample)
            self.settings.connect("destroy", lambda *_: setattr(self, "settings", None))
            self.settings.connect("notify::is-active", self._focus_changed)
        self.settings.present()

    @staticmethod
    def _choice_menu(title, choices, current, on_pick):
        choices = dict(choices)
        choices.setdefault(current, current)     # a custom id from config.json
        sub, group = Gtk.Menu(), None
        for value, label in choices.items():
            item = Gtk.RadioMenuItem(label=label, group=group)
            group = group or item
            item.set_active(value == current)
            item.connect("toggled", lambda i, v=value: i.get_active() and on_pick(v))
            sub.append(item)
        parent = Gtk.MenuItem(label=title)
        parent.set_submenu(sub)
        return parent

    def _place(self):
        d = Gdk.Display.get_default()
        geo = (d.get_primary_monitor() or d.get_monitor(0)).get_geometry()
        self.move(geo.x + (geo.width - WIDTH) // 2, geo.y + 44)

    # -- events -------------------------------------------------------------
    def _key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.on_stop() if self.is_busy else self.hide()
            return True

    def _drag(self, _w, ev):
        if ev.button == 1:
            self.begin_move_drag(1, int(ev.x_root), int(ev.y_root), ev.time)

    def _submit(self, _e):
        text = self.entry.get_text().strip()
        if text:
            self.entry.set_text("")
            self._drop_focus()
            self.on_submit(text)

    def _typed(self, entry):
        self.last_key = time.monotonic() if entry.get_text() else 0.0

    def _focus_changed(self, *_):
        self.focused = self.is_active()
        self.in_settings = bool(self.settings and self.settings.is_active())

    def composing(self):
        """The user is part-way through typing a message. Safe from any thread."""
        return self.focused and time.monotonic() - self.last_key < 5

    @on_main
    def release_focus(self):
        if self.is_active():
            self._drop_focus()

    def _drop_focus(self):
        """Give keyboard focus back to whatever the user had open."""
        self.focused = False
        x, y = self.get_position()
        self.hide()
        self.set_focus_on_map(False)
        self.show()
        self.move(x, y)
        self.set_keep_above(True)

    def _answer(self, ok):
        if self.pending:
            self.pending["ok"] = ok
            self.pending["done"].set()
            self.pending = None

    def summon(self):
        self.set_focus_on_map(True)
        self.show()
        self.set_keep_above(True)
        self.present_with_time(Gtk.get_current_event_time())
        self.entry.grab_focus()

    # -- called from any thread -----------------------------------------------
    @on_main
    def status(self, text, error=False):
        ctx = self.status_label.get_style_context()
        (ctx.add_class if error else ctx.remove_class)("error")
        self.status_label.set_text(text)
        self.status_label.set_visible(bool(text))

    @on_main
    def text(self, chunk, new):
        self.reply = chunk if new else self.reply + chunk
        self.text_label.set_text(self.reply.strip()[-600:])
        self.text_label.set_visible(bool(self.reply.strip()))

    @on_main
    def busy(self, on):
        self.is_busy = on
        self.stop.set_visible(on)

    @on_main
    def mic_state(self, state):
        self.mic.set_label({"off": "Mic", "loading": "Loading", "on": "Listening",
                            "speech": "Hearing you"}[state])
        ctx = self.mic.get_style_context()
        (ctx.add_class if state in ("on", "speech") else ctx.remove_class)("live")

    @on_main
    def draw(self, shapes, add=False):
        self.overlay.set_shapes(shapes, add)

    @on_main
    def press(self, down):
        self.cursor.pressed = down
        self.cursor.queue_draw()

    @on_main
    def jump(self, x, y):
        self.cursor.anim += 1
        self.cursor.put(*self._to_screen(x, y))

    def glide(self, x, y):
        """Start moving Claude's cursor; returns how long the caller should wait."""
        x, y = self._to_screen(x, y)
        old = self.cursor.at or (x, y)
        seconds = min(0.28, 0.08 + math.dist(old, (x, y)) / 6000) if old != (x, y) else 0.0
        GLib.idle_add(lambda: self.cursor.glide(x, y, seconds) and False)
        return seconds

    def find_mouse(self, nudge):
        """Where the user's mouse is, in portal coordinates, or None. Takes ~70 ms.

        nudge(pixels) moves the mouse sideways: there and back makes it report in,
        even when touch input has hidden it."""
        if not self.geo or not self.overlay.composited:
            return None
        GLib.idle_add(lambda: self.probe.open(self.geo) and False)
        try:
            time.sleep(0.03)
            nudge(1)
            nudge(-1)
            time.sleep(0.04)
            at = self.probe.at
        finally:
            gone = threading.Event()
            GLib.idle_add(lambda: (self.probe.hide(), gone.set()) and False)
            gone.wait(1)
        return at and ((at[0] - self.geo.x) / self.overlay.kx, (at[1] - self.geo.y) / self.overlay.ky)

    def _to_screen(self, x, y):
        g = self.geo
        return (g.x + x * self.overlay.kx, g.y + y * self.overlay.ky) if g else (x, y)

    @on_main
    def hide_cursor(self):
        self.cursor.anim += 1
        self.cursor.hide()

    @on_main
    def place_overlay(self, position, size):
        d = Gdk.Display.get_default()
        geos = [d.get_monitor(i).get_geometry() for i in range(d.get_n_monitors())]
        geo = min(geos, key=lambda g: abs(g.x - position[0]) + abs(g.y - position[1]))
        self.geo = geo
        self.overlay.place(geo, size)

    def confirm(self, question, halt, timeout=300):
        """Show the Allow card and block the calling (worker) thread."""
        p = {"ok": False, "done": threading.Event()}

        def show():
            self.pending = p
            self.question.set_text(question)
            self.card.set_no_show_all(False)
            self.card.show_all()
            self.show()

        def clear():
            self.pending = None
            self.card.hide()

        GLib.idle_add(lambda: show() and False)
        for _ in range(timeout * 10):
            if p["done"].wait(0.1) or halt.is_set():
                break
        GLib.idle_add(lambda: clear() and False)
        return p["ok"]
