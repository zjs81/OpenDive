import json
import threading
import time
import unittest

from PIL import Image

from opendive import tools
from opendive.config import DEFAULTS


class FakePortal:
    size, position = (2560, 1440), (0, 0)

    def __init__(self):
        self.log, self.user_at, self.t = [], None, time.monotonic() - 10

    def connect(self): pass
    def close(self): pass
    def settle(self, **k): pass
    def screenshot(self): return Image.new("RGB", self.size, "white")
    def _ev(self, *a): self.log.append(a); self.t = time.monotonic()
    def move(self, x, y): self._ev("move", round(x), round(y))
    def button(self, b, d): self._ev("button", b, d)
    def scroll(self, x, y): self._ev("scroll", x, y)
    def keysym(self, s, d): self._ev("key", s, d)
    def touch(self, x, y, moving=False): self._ev("drag" if moving else "touch", round(x), round(y))
    def touch_up(self): self._ev("up")
    def user_active(self): return False
    def nudge(self, dx): pass
    def idle_seconds(self): return 10


class FakeUI:
    answer = True
    def status(self, *a): pass
    focused = in_settings = False
    def press(self, d): pass
    def find_mouse(self, nudge): return None
    def jump(self, x, y): self.at = (x, y)
    def glide(self, x, y): self.at = (x, y); return 0
    def release_focus(self): self.focused = False
    def draw(self, s, add=False): self.shapes, self.add = s, add
    def confirm(self, q, halt): self.q = q; return self.answer


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.p, self.ui, self.jobs = FakePortal(), FakeUI(), []
        self.t = tools.Toolbox(dict(DEFAULTS), self.p, self.ui, lambda *a: self.jobs.append(a))

    def act(self, *actions):
        return self.t.call("act", {"status": "x", "actions": list(actions)})

    def test_click_scales_to_screen(self):
        r = self.act({"do": "click", "x": 683, "y": 384})
        self.assertNotIn("isError", r)
        self.assertEqual(r["content"][0]["type"], "image")
        self.assertEqual(self.p.log, [("touch", 1280, 720), ("up",)])
        self.assertAlmostEqual(self.ui.at[0], 1280, delta=1)

    def test_mouse_only_when_asked(self):
        self.act({"do": "double_click", "x": 5, "y": 5}, {"do": "drag", "x": 5, "y": 5, "to_x": 90, "to_y": 90},
                 {"do": "scroll", "x": 300, "y": 300, "dy": 9})
        self.assertFalse([e for e in self.p.log if e[0] in ("move", "button", "scroll")])
        self.assertEqual(sum(e[0] == "touch" for e in self.p.log), sum(e[0] == "up" for e in self.p.log))
        self.act({"do": "move", "x": 5, "y": 5, "mouse": True})
        self.assertEqual(self.p.log[-1][0], "move")

    def test_scroll_distance(self):
        self.act({"do": "scroll", "x": 683, "y": 384, "dy": 10})
        total, down = 0, None
        for e in self.p.log:
            if e[0] == "touch": down = last = e[2]
            elif e[0] == "drag": last = e[2]
            else: total += down - last
        self.assertAlmostEqual(total, 10 * 80 * 2560 / 1366, delta=8)

    def test_out_of_bounds_rejected(self):
        self.assertTrue(self.act({"do": "click", "x": 5000, "y": 5})["isError"])
        self.assertEqual(self.p.log, [])

    def test_chords(self):
        self.assertEqual(tools.parse_chord("ctrl+C"), [0xFFE3, ord("c")])
        self.assertEqual(tools.parse_chord("f5"), [0xFFC2])
        self.assertEqual(tools.parse_chord("ctrl++"), [0xFFE3, ord("+")])
        self.assertEqual(tools.parse_chord("+"), [ord("+")])
        self.assertEqual(tools.parse_chord("Return"), [0xFF0D])
        with self.assertRaises(ValueError):
            tools.parse_chord("ctrl+nonsense")

    def test_keys_always_released(self):
        self.act({"do": "key", "key": "ctrl+shift+t"}, {"do": "type", "text": "Hé\n"})
        down = set()
        for _, s, d in self.p.log:
            (down.add if d else down.discard)(s)
        self.assertEqual(down, set())

    def test_holds_still_while_user_talks(self):
        self.t.listening = lambda: time.monotonic() < until
        until = time.monotonic() + 0.4
        t0 = time.monotonic()
        self.assertNotIn("isError", self.act({"do": "key", "key": "a"}))
        self.assertGreater(time.monotonic() - t0, 0.35)

    def test_never_types_into_own_bar(self):
        self.ui.focused = True
        self.act({"do": "type", "text": "x"})
        self.assertFalse(self.ui.focused)

    def test_echo_filter_and_sentences(self):
        from opendive.audio import Audio
        a = Audio(dict(DEFAULTS), None, None, None)
        a.on, a.can_speak, out = True, True, []
        a._tell = lambda **m: out.append(m)
        for c in ("Sure, open", "ing settings. Then", " night light", "."):
            a.feed(c)
        a.feed("", end=True)
        self.assertEqual(out, [{"say": "Sure, opening settings."}, {"say": "Then night light."}])
        self.assertTrue(a._is_echo("opening settings then night light"))
        self.assertFalse(a._is_echo("no, the other button please"))
        self.assertFalse(a._is_echo("stop"))

    def test_stop_blocks_everything(self):
        self.t.halt.set()
        self.assertTrue(self.act({"do": "key", "key": "a"})["isError"])
        self.assertEqual(self.p.log, [])

    def test_stop_during_typing(self):
        threading.Timer(0.3, self.t.halt.set).start()
        r = self.act({"do": "type", "text": "a" * 2000})
        self.assertIn("Interrupted", r["content"][0]["text"])
        self.assertLess(len(self.p.log), 4000)

    def test_delegate_needs_consent(self):
        args = {"directory": "/tmp", "task": "t"}
        self.ui.answer = False
        self.t.call("delegate_coding", args)
        self.assertEqual(self.jobs, [])
        self.ui.answer = True
        self.t.call("delegate_coding", args)
        self.assertEqual(len(self.jobs), 1)

    def test_open_rejects_other_schemes(self):
        self.assertTrue(self.t.call("open", {"target": "file:///etc/passwd"})["isError"])

    def test_zoom_and_draw(self):
        self.assertNotIn("isError", self.t.call("look", {"region": [10, 10, 200, 100]}))
        self.t.call("draw", {"shapes": [{"kind": "circle", "x": 683, "y": 384}]})
        self.assertAlmostEqual(self.ui.shapes[0]["x"], 1280, delta=1)

    def test_draw_everything(self):
        r = self.t.call("draw", {"mode": "add", "shapes": [
            {"kind": "path", "points": [[1, 1], [50, 80], [90, 10]], "color": "red"},
            {"kind": "text", "x": 5, "y": 5, "text": "hi", "color": "#00ff00"},
            {"kind": "highlight", "x": 1, "y": 1, "x2": 9, "y2": 9}]})
        self.assertNotIn("isError", r)
        self.assertTrue(self.ui.add)
        self.assertEqual(self.ui.shapes[1]["rgb"], (0, 1, 0))
        for bad in ({"kind": "arrow", "x": 1, "y": 1}, {"kind": "path", "points": [[1, 1]]},
                    {"kind": "text", "x": 1, "y": 1}, {"kind": "circle", "x": 1, "y": 1, "color": "zz"}):
            self.assertTrue(self.t.call("draw", {"shapes": [bad]})["isError"], bad)

    def test_mcp_protocol(self):
        h = lambda **m: tools.handle(self.t, m)
        self.assertEqual(h(id=1, method="initialize", params={"protocolVersion": "z"})["result"]["protocolVersion"], "z")
        self.assertIsNone(h(method="notifications/initialized"))
        self.assertIn("error", h(id=2, method="nope"))
        json.dumps(h(id=3, method="tools/list"))


if __name__ == "__main__":
    unittest.main()
