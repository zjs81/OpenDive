"""The tools Claude gets, and the small MCP server that exposes them."""
import base64
import io
import json
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio  # noqa: E402

ALIASES = {
    "ctrl": "Control_L", "control": "Control_L", "shift": "Shift_L", "alt": "Alt_L",
    "super": "Super_L", "meta": "Super_L", "win": "Super_L", "cmd": "Super_L",
    "enter": "Return", "esc": "Escape", "backspace": "BackSpace", "del": "Delete",
    "pageup": "Page_Up", "pagedown": "Page_Down", "space": "space", "tab": "Tab",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "home": "Home", "end": "End", "delete": "Delete", "insert": "Insert",
}


class Halted(Exception):
    """The user pressed Stop or said something new."""


def launch(*cmd):
    """Start something that is the user's, not ours: it gets a normal environment,
    keeps its chatter out of our terminal, and outlives us."""
    env = {k: v for k, v in os.environ.items() if k != "GDK_BACKEND"}
    subprocess.Popen(cmd, env=env, cwd=Path.home(), start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def parse_chord(chord):
    names = ["plus" if p == "" else p for p in re.split(r"\+(?!$)", chord.strip())]
    syms = []
    for n in names:
        n = n.strip()
        if n == "+":
            n = "plus"
        sym = Gdk.keyval_from_name(ALIASES.get(n.lower(), n))
        if sym in (0, 0xFFFFFF) and len(n) == 1:
            sym = Gdk.unicode_to_keyval(ord(n))
        if sym in (0, 0xFFFFFF):
            sym = Gdk.keyval_from_name(n.upper())   # f5 -> F5
        if sym in (0, 0xFFFFFF):
            raise ValueError(f"unknown key {n!r}")
        syms.append(sym)
    # Letters in a chord are the physical key: "ctrl+C" means ctrl+c.
    return [Gdk.keyval_to_lower(s) if len(syms) > 1 else s for s in syms]


COLORS = {"yellow": "#ffd166", "red": "#ff5a4f", "green": "#5fd38d", "blue": "#4da3ff",
          "teal": "#7fd1c7", "white": "#ffffff", "black": "#111111"}


def parse_color(name):
    code = COLORS.get(name.lower(), name)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", code):
        raise ValueError(f"unknown color {name!r}")
    return tuple(int(code[i:i + 2], 16) / 255 for i in (1, 3, 5))


def char_keysym(c):
    return {"\n": 0xFF0D, "\t": 0xFF09}.get(c) or Gdk.unicode_to_keyval(ord(c))


_num = {"type": "number"}
TOOLS = [
    {"name": "look",
     "description": "See the screen now. Pass region [x0,y0,x1,y1] to zoom into small text; "
                    "click coordinates always refer to the full image, never the zoomed one.",
     "inputSchema": {"type": "object", "properties": {
         "region": {"type": "array", "items": _num, "minItems": 4, "maxItems": 4}}}},
    {"name": "act",
     "description": "Do a batch of pointer/keyboard actions in order, then return the resulting "
                    "screen. Batch everything whose outcome is predictable. You have your own pointer, "
                    "which acts by touch; the user keeps their mouse.",
     "inputSchema": {"type": "object", "required": ["status", "actions"], "properties": {
         "status": {"type": "string", "description": "2-5 words shown to the user, e.g. 'Opening settings'"},
         "actions": {"type": "array", "minItems": 1, "items": {
             "type": "object", "required": ["do"], "properties": {
                 "do": {"enum": ["click", "double_click", "move", "drag", "scroll", "type", "key", "wait"]},
                 "x": _num, "y": _num,
                 "to_x": {**_num, "description": "drag end"}, "to_y": _num,
                 "button": {"enum": ["left", "right", "middle"]},
                 "dx": {**_num, "description": "scroll notches, right is positive"},
                 "dy": {**_num, "description": "scroll notches, down is positive; give x,y over the thing to scroll"},
                 "mouse": {"type": "boolean", "description": "borrow the user's real mouse for this action. "
                           "Only for what touch can't do: hover menus, selecting text by dragging, "
                           "or when touch visibly had no effect"},
                 "text": {"type": "string", "description": "for type"},
                 "key": {"type": "string", "description": "for key, e.g. 'ctrl+l', 'Return', 'alt+Tab'"},
                 "ms": {**_num, "description": "for wait, max 5000"}}}}}}},
    {"name": "scroll",
     "description": "Turn the scroll wheel over a spot, then return the resulting screen. "
                    "Says so if nothing moved, which usually means the end was reached or the "
                    "spot isn't scrollable.",
     "inputSchema": {"type": "object", "required": ["direction"], "properties": {
         "direction": {"enum": ["down", "up", "left", "right"]},
         "amount": {**_num, "description": "wheel notches, default 5; about 10 is one screenful"},
         "x": {**_num, "description": "what to scroll; default is where your cursor is"}, "y": _num}}},
    {"name": "open",
     "description": "Launch an installed app by name, or open an http(s) URL in the default browser. "
                    "Faster than clicking through menus.",
     "inputSchema": {"type": "object", "required": ["target"], "properties": {
         "target": {"type": "string"}}}},
    {"name": "draw",
     "description": "Draw or write on top of the user's screen: circle something, sketch freehand, "
                    "highlight, point with arrows, or put up notes and step-by-step text. Drawings "
                    "stay until cleared and never block clicks. mode 'replace' (default) swaps out "
                    "everything drawn before, 'add' keeps it. Replace with an empty list to clear.",
     "inputSchema": {"type": "object", "required": ["shapes"], "properties": {
         "mode": {"enum": ["replace", "add"]},
         "shapes": {"type": "array", "items": {"type": "object", "required": ["kind"], "properties": {
             "kind": {"enum": ["circle", "box", "highlight", "line", "arrow", "path", "text"]},
             "x": {**_num, "description": "circle centre, text top-left, or the start corner/point"}, "y": _num,
             "x2": {**_num, "description": "opposite corner, line end or arrow tip"}, "y2": _num,
             "r": {**_num, "description": "circle radius"},
             "points": {"type": "array", "minItems": 2, "description": "path: [[x,y],...], drawn as a smooth stroke",
                        "items": {"type": "array", "items": _num, "minItems": 2, "maxItems": 2}},
             "closed": {"type": "boolean", "description": "path: join the end to the start"},
             "fill": {"type": "boolean", "description": "tint the inside of a circle, box or closed path"},
             "color": {"type": "string", "description": "yellow (default), red, green, blue, teal, white, black or #rrggbb"},
             "thickness": {**_num, "description": "stroke width, default 3"},
             "text": {"type": "string", "description": "the text itself, or a label for any other shape; may have line breaks"},
             "size": {**_num, "description": "text height, default 14"},
             "max_width": {**_num, "description": "wrap text at this width, default 320"},
             "plain": {"type": "boolean", "description": "text without its dark backing"}}}}}}},
    {"name": "confirm",
     "description": "Ask the user to allow a consequential step. Blocks until they answer.",
     "inputSchema": {"type": "object", "required": ["question"], "properties": {
         "question": {"type": "string", "description": "Exactly what will happen, with names and amounts"}}}},
    {"name": "delegate_coding",
     "description": "Start a separate Claude Code agent in a project directory for programming work. "
                    "Runs in the background; you get a message when it finishes. The user confirms first.",
     "inputSchema": {"type": "object", "required": ["directory", "task"], "properties": {
         "directory": {"type": "string"}, "task": {"type": "string"}}}},
]


class Toolbox:
    """Runs tool calls one at a time. `ui` and `agent` are duck-typed."""

    def __init__(self, cfg, portal, ui, delegate):
        self.cfg, self.portal, self.ui, self.delegate = cfg, portal, ui, delegate
        self.halt = threading.Event()
        self.lock = threading.Lock()
        self.progress = ""
        self.cursor = None              # where our own cursor last was, in portal coordinates
        self.announce = lambda text: None
        self.listening = lambda: False   # true while the user is talking or typing to us

    # -- dispatch --------------------------------------------------------
    def call(self, name, args):
        with self.lock:   # nothing can click while a confirmation is open
            try:
                self._check()
                fn = getattr(self, "t_" + name, None)
                if not fn:
                    raise ValueError(f"unknown tool {name}")
                return {"content": fn(**args)}
            except Halted as e:
                return self._error(str(e))
            except Exception as e:
                return self._error(f"{type(e).__name__}: {e}")

    @staticmethod
    def _error(text):
        return {"content": [{"type": "text", "text": text}], "isError": True}

    def _check(self):
        if self.halt.is_set():
            raise Halted("Interrupted by the user. End your turn now.")

    # -- screen ----------------------------------------------------------
    def _scale(self):
        w, h = self.portal.size
        return max(1.0, max(w, h) / self.cfg["max_edge"])

    def _point(self, x, y):
        s, (w, h) = self._scale(), self.portal.size
        x, y = x * s, y * s
        if not (0 <= x <= w and 0 <= y <= h):
            raise ValueError("coordinates are outside the screen")
        return min(x, w - 1), min(y, h - 1)

    def _image(self, region=None):
        img = self.portal.screenshot()
        w, h = self.portal.size
        out = (round(w / self._scale()), round(h / self._scale()))
        if region:
            k = img.width / out[0]
            x0, y0, x1, y1 = (v * k for v in region)
            box = (max(0, min(x0, x1)), max(0, min(y0, y1)),
                   min(img.width, max(x0, x1)), min(img.height, max(y0, y1)))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                raise ValueError("region is too small")
            img = img.crop(tuple(int(v) for v in box))
            f = min(out[0] / img.width, out[1] / img.height, 3)
            out = (max(1, round(img.width * f)), max(1, round(img.height * f)))
        buf = io.BytesIO()
        img.resize(out).save(buf, "JPEG", quality=82)
        return [{"type": "image", "mimeType": "image/jpeg",
                 "data": base64.b64encode(buf.getvalue()).decode()}]

    def t_look(self, region=None):
        self.portal.connect()
        return self._image(region)

    # -- actions ---------------------------------------------------------
    def _pause_point(self):
        """Between inputs: stop if told to, and hold still while the user is talking to us."""
        self._check()
        deadline = time.monotonic() + 15
        while self.listening() and time.monotonic() < deadline:
            time.sleep(0.03)
            self._check()

    def _go(self, x, y):
        """Glide Claude's own cursor to a point in image coordinates."""
        p = self._point(x, y)
        time.sleep(self.ui.glide(*p))
        self.cursor = p
        return p

    def _tap(self, p, hold=0.04):
        self.portal.touch(*p)
        self.ui.press(True)
        try:
            self.halt.wait(hold)
        finally:
            self.portal.touch_up()
            self.ui.press(False)

    def _stroke(self, a, b, down, move, up, steps=12, before=0.0, after=0.0):
        down()
        self.ui.press(True)
        try:
            time.sleep(before)
            for i in range(1, steps + 1):
                p = [s + (e - s) * i / steps for s, e in zip(a, b)]
                move(*p)
                self.ui.jump(*p)
                time.sleep(0.012)
            time.sleep(after)
        finally:
            up()
            self.ui.press(False)

    def _swipe(self, p, dx, dy):
        """Scroll by dragging a finger; holding before lifting prevents a fling."""
        w, h = self.portal.size
        left = [dx * 80 * self._scale(), dy * 80 * self._scale()]
        while abs(left[0]) > 1 or abs(left[1]) > 1:
            self._pause_point()
            step = [max(-0.35 * n, min(0.35 * n, v)) for n, v in zip((w, h), left)]
            end = [max(4, min(n - 4, s - v)) for n, s, v in zip((w, h), p, step)]
            # Not enough room in that direction: start further back.
            start = [max(4, min(n - 4, e + v)) for n, e, v in zip((w, h), end, step)]
            self._stroke(start, end, lambda: self.portal.touch(*start),
                         lambda x, y: self.portal.touch(x, y, True), self.portal.touch_up, after=0.08)
            left = [v - s for v, s in zip(left, step)]

    def _do(self, a):
        kind = a["do"]
        if kind == "type":
            self._own_keyboard()
            for i, c in enumerate(a["text"]):
                if i % 10 == 0:
                    self._pause_point()
                    self._own_keyboard()
                self._press([char_keysym(c)])
        elif kind == "key":
            self._own_keyboard()
            self._press(parse_chord(a["key"]))
        elif kind == "wait":
            self.halt.wait(min(a.get("ms", 500), 5000) / 1000)
        elif kind == "scroll" and "x" not in a:
            raise ValueError("scroll needs x and y")
        else:
            p = self._go(a["x"], a["y"])
            end = self._point(a["to_x"], a["to_y"]) if kind == "drag" else None
            self._check()
            (self._with_mouse if a.get("mouse") else self._with_touch)(kind, a, p, end)

    def _with_touch(self, kind, a, p, end):
        if kind == "click":
            # Long-press is the touch equivalent of a right click.
            self._tap(p, 0.8 if a.get("button") == "right" else 0.04)
        elif kind == "double_click":
            self._tap(p)
            time.sleep(0.06)
            self._tap(p)
        elif kind == "drag":
            self._stroke(p, end, lambda: self.portal.touch(*p),
                         lambda x, y: self.portal.touch(x, y, True), self.portal.touch_up, before=0.1)
        elif kind == "scroll":
            self._scroll(p, a.get("dx", 0), a.get("dy", 0))

    def _with_mouse(self, kind, a, p, end):
        for _ in range(30):               # let the user finish what they are doing
            if self.portal.idle_seconds() > 0.5:
                break
            time.sleep(0.1)
            self._check()
        b = a.get("button", "left")
        home = None if kind == "move" else self.ui.find_mouse(self.portal.nudge)   # hovering has to stay put
        try:
            self._mouse_action(kind, a, p, end, b)
        finally:
            if home:
                time.sleep(0.03)
                self.portal.move(*home)

    def _mouse_action(self, kind, a, p, end, b):
        self.portal.move(*p)
        time.sleep(0.03)
        if kind in ("click", "double_click"):
            for _ in range(2 if kind == "double_click" else 1):
                self.portal.button(b, True)
                time.sleep(0.02)
                self.portal.button(b, False)
                time.sleep(0.03)
        elif kind == "drag":
            self._stroke(p, end, lambda: self.portal.button(b, True), self.portal.move,
                         lambda: self.portal.button(b, False))
        elif kind == "scroll":
            self._turn_wheel(a.get("dx", 0), a.get("dy", 0))

    def _turn_wheel(self, dx, dy):
        for axis, n in enumerate((int(dx), int(dy))):
            for _ in range(min(abs(n), 100)):
                self._check()
                step = 1 if n > 0 else -1
                self.portal.scroll(*((step, 0) if axis == 0 else (0, step)))
                time.sleep(0.008)

    def _scroll(self, p, dx, dy):
        """The real wheel, putting the user's mouse back afterwards. Swipe instead if
        they are using the mouse right now or we can't tell where to put it back."""
        home = None if self.portal.user_active() else self.ui.find_mouse(self.portal.nudge)
        if not home:
            return self._swipe(p, dx, dy)
        try:
            self.portal.move(*p)
            time.sleep(0.03)
            self._turn_wheel(dx, dy)
            time.sleep(0.03)
        finally:
            self.portal.move(*home)

    def t_scroll(self, direction, amount=5, x=None, y=None):
        self.portal.connect()
        self.ui.status(f"Scrolling {direction}")
        self._pause_point()
        w, h = self.portal.size
        if x is not None and y is not None:
            p = self._go(x, y)
        else:
            p = self.cursor or (w / 2, h / 2)
            time.sleep(self.ui.glide(*p))
        n = abs(amount)
        dx, dy = {"down": (0, n), "up": (0, -n), "right": (n, 0), "left": (-n, 0)}[direction]
        area = [int(v) for v in (max(0, p[0] - w / 6), max(0, p[1] - h / 6),
                                 min(w, p[0] + w / 6), min(h, p[1] + h / 6))]
        before = self._patch(area)
        self._scroll(p, dx, dy)
        self.portal.settle()
        self._check()
        out = self._image()
        if self._patch(area) == before:
            out.insert(0, {"type": "text", "text": "Nothing moved there."})
        return out

    def _patch(self, area):
        """A small, blurred copy of part of the screen, for spotting real changes."""
        img = self.portal.screenshot()
        k = img.width / self.portal.size[0]
        img = img.crop([int(v * k) for v in area]).convert("L")
        # Our own cursor sits in the middle and is there both times.
        return img.resize((48, 48)).quantize(16, dither=0).convert("L").tobytes()

    def _own_keyboard(self):
        """Never type into our own bar."""
        while self.ui.in_settings:           # nor into our Settings window
            self._check()
            time.sleep(0.1)
        if self.ui.focused:
            self.ui.release_focus()
            time.sleep(0.2)

    def _press(self, syms):
        down = []
        try:
            for s in syms:
                self.portal.keysym(s, True)
                down.append(s)
        finally:
            for s in reversed(down):   # never leave a modifier stuck
                self.portal.keysym(s, False)
        time.sleep(0.003)

    def t_act(self, actions, status="Working"):
        self.portal.connect()
        self.ui.status(status)
        for i, a in enumerate(actions):
            self.progress = f"{i} of {len(actions)} actions of '{status}' were done."
            self._pause_point()
            try:
                self._do(a)
            except (KeyError, ValueError) as e:
                raise ValueError(f"action {i} ({a.get('do')}) is invalid: {e}. "
                                 f"{i} earlier action(s) were done.") from e
            self._check()
            time.sleep(self.cfg["action_delay_ms"] / 1000)
        self.progress = ""
        self.portal.settle()
        self._check()
        return self._image()

    def t_open(self, target):
        self.ui.status(f"Opening {target[:40]}")
        if re.match(r"https?://", target):
            launch("xdg-open", target)
        else:
            want = target.lower().removesuffix(".desktop")
            apps = [a for a in Gio.AppInfo.get_all() if a.should_show()]
            rank = lambda a: (a.get_display_name().lower() != want, len(a.get_display_name()))
            hits = sorted((a for a in apps if want in a.get_display_name().lower()
                           or want in (a.get_id() or "").lower()), key=rank)
            if not hits:
                raise ValueError(f"no installed app matches {target!r}")
            launch("gio", "launch", hits[0].get_filename())
        self.portal.connect()
        self.portal.settle(quiet=0.4, minimum=0.8, limit=4)
        return self._image()

    def t_draw(self, shapes, mode="replace"):
        self.portal.connect()
        out, k = [], self._scale()
        needs = {"box": 2, "highlight": 2, "line": 2, "arrow": 2, "path": 0}
        for n, s in enumerate(shapes):
            s = dict(s)
            try:
                if s["kind"] == "path":
                    s["points"] = [self._point(*p) for p in s["points"]]
                    if len(s["points"]) < 2:
                        raise ValueError("a path needs at least 2 points")
                    s["x"], s["y"] = s["points"][0]
                else:
                    s["x"], s["y"] = self._point(s["x"], s["y"])
                if needs.get(s["kind"]):
                    s["x2"], s["y2"] = self._point(s["x2"], s["y2"])
                if s["kind"] == "text" and not s.get("text"):
                    raise ValueError("text is empty")
                s["rgb"] = parse_color(s.get("color", "yellow"))
            except (KeyError, ValueError) as e:
                raise ValueError(f"shape {n} is invalid: {e}. Nothing was drawn.") from e
            for key, default in (("r", 30), ("thickness", 3), ("size", 14), ("max_width", 320)):
                s[key] = max(1, s.get(key, default)) * k
            out.append(s)
        self.ui.draw(out, mode == "add")
        return [{"type": "text", "text": "Drawn." if out else "Cleared."}]

    def _ask(self, question):
        self.announce(question)
        ok = self.ui.confirm(question, self.halt)
        self._check()
        return ok

    def t_confirm(self, question):
        return [{"type": "text", "text": "Allowed. Do exactly that and nothing beyond it."
                 if self._ask(question) else "Denied. Do not do it, by any route."}]

    def t_delegate_coding(self, directory, task):
        path = Path(directory).expanduser().resolve()
        if not path.is_dir():
            raise ValueError(f"{path} is not a directory")
        if not self._ask(f"Start a Claude Code agent in {path}?\n\n{task}"):
            return [{"type": "text", "text": "Denied."}]
        self.delegate(path, task)
        return [{"type": "text", "text": "Started in the background."}]


# -- MCP over a unix socket (newline-delimited JSON-RPC) ---------------------
def handle(toolbox, msg):
    method, params = msg.get("method"), msg.get("params") or {}
    if "id" not in msg or method is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "opendive", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = toolbox.call(params.get("name"), params.get("arguments") or {})
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": msg["id"],
                "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": msg["id"], "result": result}


def listen(path, on_client):
    """Serve a private unix socket, one daemon thread per client."""
    Path(path).unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    os.chmod(path, 0o600)
    srv.listen()

    def loop():
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=on_client, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def serve_mcp(toolbox, path):
    def client(conn):
        with conn, conn.makefile("rwb") as f:
            try:
                for line in f:
                    reply = handle(toolbox, json.loads(line))
                    if reply:
                        f.write(json.dumps(reply).encode() + b"\n")
                        f.flush()
            except (OSError, ValueError):
                pass
    listen(path, client)
