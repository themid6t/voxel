"""Hotkey state machine cases (no devices needed): uv run test_keys.py"""
from evdev import ecodes as e
from voxel import Hotkey, HOTKEY, key_codes, key_name
from voxel import chord as parse_chord

C, M, V, ESC, LEFT, A = e.KEY_LEFTCTRL, e.KEY_LEFTMETA, e.KEY_V, e.KEY_ESC, e.KEY_LEFT, e.KEY_A


def run(events):
    hk, out = Hotkey(HOTKEY), []
    for code, pressed, t in events:
        out += hk.feed(code, pressed, t)
    return out, hk.mode


def chord(t, hold, keys=(C, M)):
    return [(k, 1, t) for k in keys] + [(k, 0, t + hold) for k in keys]


cases = {
    "hold and release -> stop": (chord(0, 2.0), ["start", "stop"]),
    "tap -> cancel": (chord(0, 0.1), ["start", "cancel"]),
    "tap tap -> lock, tap -> stop": (chord(0, 0.1) + chord(0.3, 0.1) + chord(5, 0.1), ["start", "cancel", "start", "lock", "stop"]),
    "tap then hold -> normal dictation": (chord(0, 0.1) + chord(0.3, 2.0), ["start", "cancel", "start", "stop"]),
    "two holds 0.3s apart -> two dictations (no lock)": (chord(0, 2.0) + chord(2.3, 2.0), ["start", "stop", "start", "stop"]),
    "slow second tap -> no lock": (chord(0, 0.1) + chord(1.0, 0.1), ["start", "cancel", "start", "cancel"]),
    "esc while holding -> cancel": ([(C, 1, 0), (M, 1, 0), (ESC, 1, 2), (ESC, 0, 2.1), (M, 0, 3), (C, 0, 3)], ["start", "cancel"]),
    "ctrl+meta+v -> cancel + repaste": ([(C, 1, 0), (M, 1, 0), (V, 1, 0.2), (V, 0, 0.3), (M, 0, 0.4), (C, 0, 0.4)],
                                        ["start", "cancel", "repaste"]),
    "ctrl+meta+left quickly -> cancel (desktop switch)": ([(C, 1, 0), (M, 1, 0), (LEFT, 1, 0.2), (LEFT, 0, 0.3), (M, 0, 0.4), (C, 0, 0.4)],
                                                          ["start", "cancel"]),
    "key after cancel window -> ignored, still dictates": ([(C, 1, 0), (M, 1, 0), (A, 1, 2), (A, 0, 2.1), (M, 0, 3), (C, 0, 3)],
                                                           ["start", "stop"]),
    "locked + ctrl+meta+left -> keeps recording": (chord(0, 0.1) + chord(0.3, 0.1) + [(C, 1, 3), (M, 1, 3), (LEFT, 1, 3.1), (LEFT, 0, 3.2), (M, 0, 3.3), (C, 0, 3.3)],
                                                  ["start", "cancel", "start", "lock"]),
    "locked + esc -> cancel": (chord(0, 0.1) + chord(0.3, 0.1) + [(ESC, 1, 4), (ESC, 0, 4.1)], ["start", "cancel", "start", "lock", "cancel"]),
    "ctrl first then meta, other order release": ([(M, 1, 0), (C, 1, 0.05), (M, 0, 2), (C, 0, 2.1)], ["start", "stop"]),
    "ctrl held while typing, then meta -> no start (not a clean chord)": ([(C, 1, 0), (A, 1, 0.1), (M, 1, 0.2), (M, 0, 1), (A, 0, 1), (C, 0, 1)], []),
}
bad = 0
for name, (evs, want) in cases.items():
    got, mode = run(evs)
    ok = got == want and mode in ("idle", "locked")
    bad += not ok
    print("ok  " if ok else "FAIL", name, "" if ok else f"got {got} (mode {mode}), want {want}")
assert not bad, f"{bad} failing"
print("test_keys ok")

# configurable keys: right alt alone holds, F12 re-pastes, backspace cancels
import evdev.ecodes as E
hk = Hotkey(parse_chord("rightalt"), key_codes("f12"), key_codes("backspace"))
assert hk.feed(E.KEY_RIGHTALT, True, 0) == ["start"] and hk.feed(E.KEY_RIGHTALT, False, 1) == ["stop"]
assert hk.feed(E.KEY_RIGHTALT, True, 2) == ["start"] and hk.feed(E.KEY_F12, True, 2.2) == ["cancel", "repaste"]
hk.feed(E.KEY_F12, False, 2.3); hk.feed(E.KEY_RIGHTALT, False, 2.4)
assert hk.feed(E.KEY_RIGHTALT, True, 5) == ["start"] and hk.feed(E.KEY_BACKSPACE, True, 7) == ["cancel"]
assert parse_chord("ctrl+alt")[1] == {E.KEY_LEFTALT, E.KEY_RIGHTALT} and key_codes("side") == {E.BTN_SIDE}
assert [key_name(c) for c in (E.KEY_RIGHTCTRL, E.KEY_F13, E.KEY_CAPSLOCK, E.BTN_SIDE)] == ["ctrl", "f13", "capslock", "side"]
print("custom keys ok")

# two bindings at once: ctrl+meta and a mouse side button; each works, and one can't start over the other
C, M = E.KEY_LEFTCTRL, E.KEY_LEFTMETA
hks = [Hotkey(parse_chord(h), key_codes("v"), key_codes("esc")) for h in ("ctrl+meta", "side")]
feed = lambda code, p, t: [a for h in hks for a in h.feed(code, p, t)]
assert feed(E.BTN_SIDE, True, 0) == ["start"] and feed(E.BTN_SIDE, False, 2) == ["stop"]
assert feed(C, True, 3) == [] and feed(M, True, 3) == ["start"] and feed(E.KEY_ESC, True, 5) == ["cancel"]
print("two bindings ok")
