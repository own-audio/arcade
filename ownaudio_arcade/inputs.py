"""Turns keyboard and joystick events into menu actions, using the button
layout EmulationStation already learned for each controller (es_input.cfg)."""
import time
import xml.etree.ElementTree as ET

import pygame

ES_INPUT = "/userdata/system/configs/emulationstation/es_input.cfg"

UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
A, B, X, Y, START, SELECT, PGUP, PGDN = "a", "b", "x", "y", "start", "select", "pageup", "pagedown"
DIRECTIONS = (UP, DOWN, LEFT, RIGHT)

KEYS = {
    pygame.K_UP: UP, pygame.K_DOWN: DOWN, pygame.K_LEFT: LEFT, pygame.K_RIGHT: RIGHT,
    pygame.K_RETURN: A, pygame.K_KP_ENTER: A, pygame.K_ESCAPE: B, pygame.K_BACKSPACE: B,
    pygame.K_PAGEUP: PGUP, pygame.K_PAGEDOWN: PGDN, pygame.K_TAB: SELECT,
    pygame.K_F1: START,
}

# A plain SDL layout for controllers EmulationStation has never seen.
FALLBACK = {"buttons": {0: A, 1: B, 2: X, 3: Y, 4: PGUP, 5: PGDN, 6: SELECT, 7: START},
            "axes": {(0, -1): LEFT, (0, 1): RIGHT, (1, -1): UP, (1, 1): DOWN}}


def _norm(name):
    return " ".join((name or "").split()).lower()


def load_es_layouts(path=ES_INPUT):
    layouts = {}
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return layouts
    for cfg in root.iter("inputConfig"):
        if cfg.get("type") != "joystick":
            continue
        buttons, axes, hats = {}, {}, {}
        for inp in cfg.iter("input"):
            name, kind = inp.get("name"), inp.get("type")
            iid, val = int(inp.get("id")), int(inp.get("value"))
            if name == "hotkey":
                continue
            if kind == "button":
                buttons.setdefault(iid, name)
            elif kind == "axis":
                axes[(iid, 1 if val > 0 else -1)] = name
            elif kind == "hat":
                hats[val] = name
        layout = {"buttons": buttons, "axes": axes, "hats": hats}
        layouts[("guid", cfg.get("deviceGUID", "").lower())] = layout
        layouts[("name", _norm(cfg.get("deviceName")))] = layout
    return layouts


class Inputs:
    REPEAT_DELAY, REPEAT_EVERY = 0.35, 0.07

    def __init__(self):
        self.layouts = load_es_layouts()
        self.sticks = {}
        self.held = {}  # direction -> (next repeat time)
        self.axis_state = {}
        pygame.key.set_repeat(350, 60)

    def _layout_for(self, js):
        guid = js.get_guid().lower() if hasattr(js, "get_guid") else ""
        for key in (("guid", guid), ("name", _norm(js.get_name()))):
            if key in self.layouts:
                return self.layouts[key]
        # SDL newer than ES may stamp a CRC into bytes 2-3 of the GUID.
        for (kind, value), layout in self.layouts.items():
            if kind == "guid" and len(value) == len(guid) == 32 and value[:4] == guid[:4] and value[8:] == guid[8:]:
                return layout
        return FALLBACK

    def add_stick(self, index):
        js = pygame.joystick.Joystick(index)
        self.sticks[js.get_instance_id()] = (js, self._layout_for(js))

    def _press(self, action, out):
        out.append(action)
        if action in DIRECTIONS:
            self.held[action] = time.monotonic() + self.REPEAT_DELAY

    def _release(self, action):
        self.held.pop(action, None)

    def handle(self, event):
        """Actions produced by one pygame event (keyboard text is separate)."""
        out = []
        if event.type == pygame.JOYDEVICEADDED:
            self.add_stick(event.device_index)
        elif event.type == pygame.JOYDEVICEREMOVED:
            self.sticks.pop(event.instance_id, None)
        elif event.type == pygame.KEYDOWN and event.key in KEYS:
            out.append(KEYS[event.key])
        elif event.type in (pygame.JOYBUTTONDOWN, pygame.JOYBUTTONUP):
            layout = self.sticks.get(event.instance_id, (None, FALLBACK))[1]
            action = layout["buttons"].get(event.button)
            if action:
                if event.type == pygame.JOYBUTTONDOWN:
                    self._press(action, out)
                else:
                    self._release(action)
        elif event.type == pygame.JOYAXISMOTION:
            layout = self.sticks.get(event.instance_id, (None, FALLBACK))[1]
            sign = 1 if event.value > 0.5 else -1 if event.value < -0.5 else 0
            key = (event.instance_id, event.axis)
            prev = self.axis_state.get(key, 0)
            if sign != prev:
                if prev:
                    a = layout["axes"].get((event.axis, prev))
                    if a:
                        self._release(a)
                if sign:
                    a = layout["axes"].get((event.axis, sign))
                    if a:
                        self._press(a, out)
                self.axis_state[key] = sign
        elif event.type == pygame.JOYHATMOTION:
            x, y = event.value
            for d in DIRECTIONS:
                self._release(d)
            for d, on in ((LEFT, x < 0), (RIGHT, x > 0), (UP, y > 0), (DOWN, y < 0)):
                if on:
                    self._press(d, out)
        return out

    def repeats(self):
        """Directions held long enough to repeat."""
        now, out = time.monotonic(), []
        for action, due in list(self.held.items()):
            if now >= due:
                out.append(action)
                self.held[action] = now + self.REPEAT_EVERY
        return out
