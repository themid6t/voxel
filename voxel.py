"""voxel: hold-to-talk dictation. Transcribes each phrase at your pauses while you're still talking,
pastes the whole thing (lowercase) when you let go.

Env: VOXEL_PRIMARY, VOXEL_FALLBACK, VOXEL_HOTKEY (default "ctrl+meta"), VOXEL_PAUSE_MS, VOXEL_OVERLAY(_POS)."""
import os, glob, json, queue, re, selectors, subprocess, sys, threading, time, datetime
import evdev
import numpy as np
from evdev import ecodes as e
from core import SR, Segmenter, Conn, join, wav_bytes
import text as textfx

PRIMARY = os.environ.get("VOXEL_PRIMARY", "http://localhost:8000/v1")      # OpenAI-compatible STT server
FALLBACK = os.environ.get("VOXEL_FALLBACK", "")                            # optional second server
PAUSE_MS = int(os.environ.get("VOXEL_PAUSE_MS", "500"))   # bench.py: best speed/accuracy balance on real recordings
MIN_HOLD = 0.3                    # shorter presses are accidental taps: ignored
CANCEL_WINDOW = 1.0               # extra key within this long after start = another shortcut -> cancel; later: ignored
PRIMARY_RETRY = 60                # after the primary fails, use the fallback first for this many seconds
LOG = os.path.expanduser("~/.local/share/voxel/history.log")
GROUPS = {"ctrl": {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}, "meta": {e.KEY_LEFTMETA, e.KEY_RIGHTMETA},
          "alt": {e.KEY_LEFTALT, e.KEY_RIGHTALT}, "shift": {e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT}}
KEYS = {"hold": os.environ.get("VOXEL_HOTKEY", "ctrl+meta"), "hold2": "", "repaste": "v", "cancel": "esc"}  # hold2: optional
MOUSE_EXTRA = frozenset({e.BTN_SIDE, e.BTN_EXTRA, e.BTN_FORWARD, e.BTN_BACK, e.BTN_TASK})   # side buttons
CLICKS = frozenset({e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE})        # never hotkeys; ignored so clicking never cancels


def key_codes(name):
    """'ctrl' -> both ctrls, 'rightalt' / 'f13' / 'capslock' -> that key, 'side' / 'btn_side' -> a mouse button."""
    name = name.strip().lower()
    if name in GROUPS: return GROUPS[name]
    for n in (name.upper(), "KEY_" + name.upper(), "BTN_" + name.upper().removeprefix("BTN_")):
        if n.startswith(("KEY_", "BTN_")) and hasattr(e, n): return {getattr(e, n)}
    raise ValueError(f"unknown key {name!r}")


def chord(spec): return [key_codes(k) for k in spec.split("+")]


def key_name(code):
    """Inverse of key_codes, for saving a captured key: left/right ctrl both become 'ctrl'."""
    for g, codes in GROUPS.items():
        if code in codes: return g
    n = e.KEY.get(code) or e.BTN.get(code)
    n = n[0] if isinstance(n, list) else n
    return n.lower().removeprefix("key_").removeprefix("btn_") if n else str(code)


HOTKEY = chord(KEYS["hold"])
TERMINALS = {"kitty", "konsole", "org.kde.konsole", "alacritty", "foot", "footclient", "wezterm",
             "org.wezfurlong.wezterm", "ghostty", "com.mitchellh.ghostty", "xterm", "yakuake",
             "gnome-terminal-server", "org.gnome.terminal", "tilix", "terminator", "warp", "st"}
VKBD_NAME = "voxel-virtual-keyboard"


def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


primary_down_until = 0.0


SETTINGS = os.path.expanduser("~/.config/voxel/settings.json")
settings = {"fillers": True, "numbers": True, "media": True, "sounds": False, "enter": False, "history_days": 30}          # persisted; toggled from the pill's right-click menu
try:
    settings.update(json.load(open(SETTINGS)))
except Exception:
    pass
settings["keys"] = {**KEYS, **settings.get("keys", {})}


def save_settings():
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True); json.dump(settings, open(SETTINGS, "w"), indent=1)


def make_hotkeys():
    """One Hotkey per dictation binding (hold, and hold2 if set, e.g. a mouse side button). A bad key name falls
    back to the defaults (and says so in the log)."""
    k = settings["keys"]
    try:
        rep, can = key_codes(k["repaste"]), key_codes(k["cancel"])
        return [Hotkey(chord(h), rep, can) for h in (k["hold"], k.get("hold2")) if h]
    except (ValueError, KeyError) as ex:
        log(f"keys in settings.json: {ex}; using defaults"); return [Hotkey(HOTKEY)]
paused = False                                          # not persisted: a restart always comes back listening
last_text = ""


class Overlay:
    """The floating pill (overlay.py, separate process: a crash there never stops dictation).
    Its right-click menu talks back on its stdout; on_menu handles those lines."""
    def __init__(self):
        self.p, self.lock, self.next_try, self.on_menu = None, threading.Lock(), 0.0, None

    def __call__(self, cmd):
        if os.environ.get("VOXEL_OVERLAY", "1") == "0":
            return
        with self.lock:
            try:
                if self.p is None or self.p.poll() is not None:
                    if time.time() < self.next_try:
                        return
                    self.next_try = time.time() + 30                 # don't respawn-loop if it keeps dying
                    self.p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "overlay.py")],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                    threading.Thread(target=self._listen, args=(self.p,), daemon=True).start()
                    self.p.stdin.write(self.settings_line().encode() + b"\n")
                self.p.stdin.write(cmd.encode() + b"\n"); self.p.stdin.flush()
            except OSError:
                self.p = None

    def settings_line(self):
        return "settings " + json.dumps(dict(settings, paused=paused, has_last=bool(last_text)))

    def _listen(self, p):
        for line in p.stdout:
            if self.on_menu:
                try:
                    self.on_menu(line.decode(errors="replace").strip())
                except Exception as ex:
                    log(f"menu command failed: {ex!r}")


overlay = Overlay()


def notify(msg):
    subprocess.Popen(["notify-send", "-a", "voxel", "-i", "audio-input-microphone", "Dictation", msg])


def _gdbus(*args):
    return subprocess.run(["gdbus", "call", "--session", *args], capture_output=True, text=True, timeout=2).stdout


class Media:
    """Pauses music/videos that are playing (any MPRIS player: Spotify, browsers, VLC...) while you dictate and
    resumes exactly those afterwards. Waits MEDIA_DELAY first, so a quick tap doesn't make the music stutter."""
    def __init__(self):
        self.paused, self.lock, self.released = [], threading.Lock(), False
        threading.Thread(target=self._pause, daemon=True).start()

    def _pause(self):
        time.sleep(MEDIA_DELAY)
        with self.lock:
            if self.released:
                return
            try:
                names = re.findall(r"'(org\.mpris\.MediaPlayer2\.[^']+)'", _gdbus(
                    "--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                    "--method", "org.freedesktop.DBus.ListNames"))
                for n in names:
                    st = _gdbus("--dest", n, "--object-path", "/org/mpris/MediaPlayer2", "--method",
                                "org.freedesktop.DBus.Properties.Get", "org.mpris.MediaPlayer2.Player", "PlaybackStatus")
                    if "Playing" in st:
                        _gdbus("--dest", n, "--object-path", "/org/mpris/MediaPlayer2", "--method",
                               "org.mpris.MediaPlayer2.Player.Pause")
                        self.paused.append(n)
                if self.paused: log(f"paused media: {', '.join(n.rsplit('.', 1)[-1] for n in self.paused)}")
            except Exception as ex:
                log(f"media pause failed: {ex!r}")

    def resume(self):
        def run():
            with self.lock:
                self.released = True
                for n in self.paused:
                    try: _gdbus("--dest", n, "--object-path", "/org/mpris/MediaPlayer2", "--method",
                                "org.mpris.MediaPlayer2.Player.Play")
                    except Exception: pass
                self.paused = []
        threading.Thread(target=run, daemon=True).start()


SOUNDS = os.path.expanduser("~/.cache/voxel")


def make_sounds():
    """Two soft 70 ms ticks (rising = recording, falling = pasted), written once."""
    os.makedirs(SOUNDS, exist_ok=True)
    for name, (f0, f1) in {"start": (660, 990), "stop": (880, 587)}.items():
        path = os.path.join(SOUNDS, name + ".wav")
        if os.path.exists(path): continue
        t = np.arange(int(SR * 0.07)) / SR
        freq = np.where(t < 0.035, f0, f1)
        tone = np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.minimum(1, np.minimum(t, 0.07 - t) / 0.008) * 0.12
        open(path, "wb").write(wav_bytes((tone * 32767).astype(np.int16)))


def sound(name):
    if settings.get("sounds"):
        subprocess.Popen(["paplay", os.path.join(SOUNDS, name + ".wav")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


MEDIA_DELAY = 0.35      # seconds held before music is paused (taps and double-tap starts never touch it)


class Session:
    """One hold of the hotkey: mic -> pause segmenter -> ordered transcription queue."""
    def __init__(self):
        # mic first: anything said while the rest initialises is buffered in the pipe, not lost
        self.mic = subprocess.Popen(["parec", "--device=@DEFAULT_SOURCE@", "--raw", f"--rate={SR}", "--channels=1",
                                     "--format=s16le", "--latency-msec=30"], stdout=subprocess.PIPE)
        self.t0, self.failed = time.time(), False
        self.backend = FALLBACK if FALLBACK and time.time() < primary_down_until else PRIMARY
        self.seg = Segmenter(PAUSE_MS)
        self.texts, self.q = [], queue.Queue()
        self.conns = {}                                       # url -> Conn (kept alive across this dictation's phrases)
        self.media = Media() if settings.get("media", True) else None
        self.loudest, self.clipped, self.samples = -200.0, 0, 0     # mic health: muted? clipping?
        self.reader = threading.Thread(target=self._read, daemon=True); self.reader.start()
        self.worker = threading.Thread(target=self._work, daemon=True); self.worker.start()

    def _read(self):
        while chunk := self.mic.stdout.read(3200):                 # 100 ms
            a = np.frombuffer(chunk, np.int16).astype(np.float32)
            db = 10 * np.log10(np.mean(a * a) / 32768 ** 2 + 1e-10)
            self.loudest = max(self.loudest, db)
            self.clipped += int(np.count_nonzero(np.abs(a) >= 32000)); self.samples += len(a)
            overlay(f"lvl {min(1.0, max(0.0, (db + 55) / 30)):.2f}")  # -55 dBFS silent .. -25 dBFS loud
            for s in self.seg.feed(chunk):
                self.q.put(s)

    def _work(self):
        global primary_down_until
        if not self._conn(self.backend).warm() and self.backend == PRIMARY and FALLBACK:   # connect while you talk
            log(f"primary unreachable ({PRIMARY}), using fallback")
            primary_down_until = time.time() + PRIMARY_RETRY
            self.backend = FALLBACK; self._conn(FALLBACK).warm()
        while (s := self.q.get()) is not None:
            self.texts.append(self._tx(s[2]))

    def _tx(self, pcm):
        global primary_down_until
        for url in filter(None, dict.fromkeys([self.backend, FALLBACK, PRIMARY])):
            try:
                text = self._conn(url).transcribe(pcm)
                self.backend = url                                 # stick to what works for the rest of this dictation
                return text
            except Exception as ex:
                log(f"transcribe failed on {url}: {ex!r}")
                if url == PRIMARY:
                    primary_down_until = time.time() + PRIMARY_RETRY
        self.failed = True
        return ""

    def _conn(self, url):
        if url not in self.conns:
            self.conns[url] = Conn(url)
        return self.conns[url]

    def stop(self):
        """Key released: flush mic, send the tail, wait for every phrase. Returns final text."""
        self.mic.terminate(); self.reader.join(2)
        if (last := self.seg.finish()):
            self.q.put(last)
        self.q.put(None); self.worker.join()
        for c in self.conns.values(): c.close()
        return textfx.clean(join(self.texts).lower(), fillers=settings["fillers"], numbers=settings["numbers"])

    def mic_problem(self):
        """'muted' if the mic gave (near) digital silence for 2s+, 'loud' if it clipped a lot, else None."""
        if self.samples >= 2 * SR and self.loudest < -75: return "muted"
        if self.samples and self.clipped / self.samples > 0.002: return "loud"
        return None

    def released(self):
        """Recording is over (paste or cancel): music can play again right away, before transcription ends."""
        if self.media: self.media.resume(); self.media = None

    def cancel(self):
        self.released()
        self.mic.terminate(); self.q.put(None)
        threading.Thread(target=lambda: (self.worker.join(), [c.close() for c in self.conns.values()]), daemon=True).start()


class Paster:
    def __init__(self):
        self.ui = evdev.UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_V, e.KEY_ENTER]}, name=VKBD_NAME)

    def _chord(self, *keys):
        for k in keys: self.ui.write(e.EV_KEY, k, 1); self.ui.syn(); time.sleep(0.008)
        for k in reversed(keys): self.ui.write(e.EV_KEY, k, 0); self.ui.syn(); time.sleep(0.008)

    def paste(self, text):
        subprocess.run(["wl-copy", "--", text], timeout=5)        # stays on the clipboard as a backup
        try:
            wid = subprocess.run(["kdotool", "getactivewindow"], capture_output=True, text=True, timeout=1).stdout.strip()
            cls = subprocess.run(["kdotool", "getwindowclassname", wid], capture_output=True, text=True,
                                 timeout=1).stdout.strip().lower()
        except Exception:
            cls = ""
        time.sleep(0.05)
        if cls in TERMINALS:
            self._chord(e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_V)
        else:
            self._chord(e.KEY_LEFTCTRL, e.KEY_V)
        return cls

    def enter(self):
        time.sleep(0.15)                                          # let the app take the paste first
        self._chord(e.KEY_ENTER)


def keyboards(want=frozenset()):
    """Keyboards, plus any device that has one of the wanted keys (e.g. a mouse whose side button is the hotkey)."""
    devs = {}
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
            caps = d.capabilities().get(e.EV_KEY, [])
            if d.name != VKBD_NAME and (e.KEY_LEFTCTRL in caps and e.KEY_A in caps or want & set(caps)):
                devs[p] = d
            else:
                d.close()
        except OSError:
            pass
    return devs


def wait_keys_free(held, state, secs=30):
    deadline = time.time() + secs
    while (held or state["sess"]) and time.time() < deadline:
        time.sleep(0.02)
    return not (held or state["sess"])


def paste_worker(jobs, paster, held, state):
    """Finishes dictations in release order and pastes each only when no key is down and no new
    recording is running, so back-to-back dictations can't collide or overwrite each other."""
    global last_text
    while True:
        sess = jobs.get()
        if sess == "repaste":
            if last_text and wait_keys_free(held, state, 5):
                cls = paster.paste(last_text + " ")
                log(f"re-pasted last dictation -> {cls or '?'}")
            continue
        text = sess.stop()
        took = time.time() - sess.release_at
        cls = ""
        if text:
            if not wait_keys_free(held, state):
                subprocess.run(["wl-copy", "--", text], timeout=5)
                notify("Keys still held: dictation left on the clipboard (Ctrl+V)")
                overlay("msg copied to clipboard: press ctrl+v")
            else:
                if settings.get("enter"):                          # send it: chat boxes, terminals, search bars
                    cls = paster.paste(text); paster.enter()
                else:
                    cls = paster.paste(text + " ")                 # trailing space: next dictation follows on
            if not last_text:
                last_text = text; overlay(overlay.settings_line())  # enables "paste last" in the menu
            last_text = text
            overlay("last " + " ".join(text.split())); sound("stop")
            log(f"{len(text)} chars, {sess.release_at - sess.t0:.1f}s audio, ready {took:.2f}s after release -> {cls or '?'}")
        problem = sess.mic_problem()
        if problem: log(f"mic {problem}: loudest {sess.loudest:.0f} dBFS, clipped {sess.clipped} samples")
        if state["sess"] is None and not sess.failed:          # a new recording owns the pill otherwise
            if problem == "muted" and not text:
                overlay("msg mic muted? nothing came through")
            elif problem == "loud":
                overlay("msg mic too loud: lower input volume")
            else:
                overlay(("paused" if paused else "idle") if text else "nope")   # heard nothing: red blip
        if sess.failed:   # keep the audio so nothing said is lost
            wav = os.path.join(os.path.dirname(LOG), f"failed-{datetime.datetime.now():%Y%m%d-%H%M%S}.wav")
            os.makedirs(os.path.dirname(wav), exist_ok=True)
            open(wav, "wb").write(wav_bytes(sess.seg.pcm))
            overlay("msg servers unreachable: audio saved")
            notify("Transcription failed on both servers" + ("; partial text pasted" if text else "") + f". Audio saved: {wav}")
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        if time.time() - trimmed[0] > 86400: trim_history(); trimmed[0] = time.time()
        with open(LOG, "a") as f:
            f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')}\t{sess.release_at - sess.t0:.1f}s\t"
                    f"{took:.2f}s\t{text}\n")


LOCK_SILENCE_STOP = 60  # hands-free stops by itself (and pastes) after this many seconds without speech
DOUBLE_TAP = 0.4        # a tap, then the hotkey pressed again within this long = hands-free (locked) recording


class Hotkey:
    """Pure hotkey logic: feed(code, pressed, t) -> list of actions: start | lock | stop | cancel | repaste.
      hold chord ............ start; release -> stop (paste). Released before MIN_HOLD -> cancel (a tap).
      tap, then hold/tap .... the second press starts recording; if that press is also a tap -> lock (keeps
                              recording hands-free); if it's held -> normal dictation.
      locked ................ tap the chord again -> stop. Chord + another key (e.g. ctrl+meta+arrow) is ignored.
      cancel key (Esc) while recording -> cancel.  Repaste key (V) within CANCEL_WINDOW -> cancel + repaste.
      other key within CANCEL_WINDOW -> cancel (it was some other ctrl+meta shortcut); later: ignored."""
    def __init__(self, groups, repaste=frozenset({e.KEY_V}), cancel=frozenset({e.KEY_ESC})):
        self.groups, self.keys, self.repaste, self.cancel = groups, set().union(*groups), repaste, cancel
        self.held, self.mode, self.t0, self.tap_end, self.second, self.dirty = set(), "idle", 0.0, -9.0, False, False

    def chord(self):
        return all(self.held & g for g in self.groups)

    def feed(self, code, pressed, t):
        was = self.chord()
        (self.held.add if pressed else self.held.discard)(code)
        now, other = self.chord(), pressed and code not in self.keys
        m = self.mode
        if m == "idle":
            if now and not was and self.held <= self.keys:
                self.mode, self.t0, self.second = "hold", t, t - self.tap_end < DOUBLE_TAP
                return ["start"]
        elif m == "hold":
            if other and code in self.cancel:                   # (KDE's Kill Window moved to meta+ctrl+shift+esc)
                self.mode = "wait"; return ["cancel"]
            if other and t - self.t0 < CANCEL_WINDOW:
                self.mode = "wait"; return ["cancel", "repaste"] if code in self.repaste else ["cancel"]
            if was and not now:
                if t - self.t0 >= MIN_HOLD:
                    self.mode, self.tap_end = "idle", -9.0; return ["stop"]
                if self.second:
                    self.mode, self.tap_end = "locked", -9.0; return ["lock"]
                self.mode, self.tap_end = "idle", t; return ["cancel"]
        elif m == "locked":
            if other and code in self.cancel:
                self.mode = "wait" if now else "idle"; return ["cancel"]
            if now and not was:
                self.dirty = not self.held <= self.keys
            elif now and other:
                self.dirty = True                                   # chord + key = some shortcut, not "stop"
            elif was and not now and not self.dirty:
                self.mode = "wait" if self.held & self.keys else "idle"; return ["stop"]
        if self.mode == "wait" and not self.held & self.keys:
            self.mode = "idle"
        return []


def main():
    global paused
    paster, sel, devs, held, jobs = Paster(), selectors.DefaultSelector(), {}, set(), queue.Queue()
    state = {"sess": None}
    threading.Thread(target=paste_worker, args=(jobs, paster, held, state), daemon=True).start()
    Segmenter(PAUSE_MS)                                              # load the VAD model now, not on first hold
    if not os.path.exists(textfx.WORDS_PATH):
        os.makedirs(os.path.dirname(textfx.WORDS_PATH), exist_ok=True)
        open(textfx.WORDS_PATH, "w").write(textfx.template())
    trim_history(); make_sounds()

    def on_menu(cmd):
        global paused, last_text
        if cmd in ("pause", "resume"):
            paused = cmd == "pause"
            if state["sess"] is None: overlay("paused" if paused else "idle")
        elif cmd.split(" ")[0] in ("fillers", "numbers", "media", "sounds", "enter") and " " in cmd:
            k, v = cmd.split()
            settings[k] = v in ("keep", "on"); save_settings()
        elif cmd == "repaste":
            jobs.put("repaste"); return
        elif cmd.startswith("history ") and cmd.split()[1].isdigit():
            settings["history_days"] = int(cmd.split()[1]); save_settings(); trim_history()
        elif cmd == "clear history":
            clear_history(); last_text = ""; overlay("last "); overlay("msg history cleared")
        elif cmd == "clear hold2":
            settings["keys"]["hold2"] = ""; save_settings(); state["hks"] = make_hotkeys()
        elif cmd.split(" ")[0] == "capture" and cmd.split(" ")[-1] in KEYS and state["sess"] is None:
            state["capture"] = (cmd.split()[-1], time.time(), set(), [])      # (which, since, held now, pressed order)
            state["rescan"] = True                                          # listen to mice too while learning
            overlay("msg " + {"hold": "hold your new dictation keys…", "hold2": "press a key or mouse button…",
                              "repaste": "press the new paste-again key…",
                              "cancel": "press the new cancel key…"}[cmd.split()[-1]]); return
        else:
            return
        log(f"menu: {cmd}"); overlay(overlay.settings_line())
    overlay.on_menu = on_menu

    state["capture"] = None
    state["hks"], state["rescan"], last_scan = make_hotkeys(), True, 0
    overlay("idle")
    log(f"voxel ready: keys={settings['keys']} pause={PAUSE_MS}ms primary={PRIMARY}")

    def capture(code, pressed):
        """Learning a new key: the keys held together, saved when they're all released."""
        which, since, down, order = state["capture"]
        if pressed:
            down.add(code); order.append(code) if code not in order else None
            if not which.startswith("hold"): down.clear()      # single keys: done on the first press
        else:
            down.discard(code)
        if order and not down:
            names = list(dict.fromkeys(key_name(c) for c in order))
            spec = "+".join(names) if which.startswith("hold") else names[0]
            state["capture"] = None
            settings["keys"][which] = spec; save_settings()
            state["hks"], state["rescan"] = make_hotkeys(), True
            log(f"keys: {which} = {spec}"); overlay(f"msg {which}: {spec}"); overlay(overlay.settings_line())

    while True:
        hks = state["hks"]
        if state["capture"] and time.time() - state["capture"][1] > 10:
            state["capture"], state["rescan"] = None, True; overlay("msg key change cancelled")
        if (state["rescan"] or time.time() - last_scan > 10) and state["sess"] is None:   # plugged-in keyboards
            want = set().union(*(h.keys | h.repaste | h.cancel for h in hks)) | (MOUSE_EXTRA if state["capture"] else set())
            found = keyboards(frozenset(want))
            for p in [p for p in devs if p not in found]:           # e.g. a mouse no longer needed: stop reading it
                sel.unregister(devs[p]); devs.pop(p).close()
            for p, d in found.items():
                if p not in devs:
                    devs[p] = d; sel.register(d, selectors.EVENT_READ)
                else:
                    d.close()
            last_scan, state["rescan"] = time.time(), False
        sess = state["sess"]
        if any(h.mode == "locked" for h in hks) and sess and sess.seg.silent_for() > LOCK_SILENCE_STOP:
            log("hands-free: no speech for a minute, stopping")
            for h in hks: h.mode = "idle"
            sess.released(); sess.release_at = time.time(); state["sess"] = None; jobs.put(sess); overlay("busy")
        for key, _ in sel.select(timeout=1):
            d = key.fileobj
            try:
                events = list(d.read())
            except OSError:                                         # unplugged
                sel.unregister(d); devs.pop(d.path, None); continue
            for ev in events:
                if ev.type != e.EV_KEY or ev.value == 2 or ev.code in CLICKS:
                    continue
                (held.add if ev.value else held.discard)(ev.code)
                if state["capture"]:
                    capture(ev.code, ev.value == 1); continue
                acts = [(h, a) for h in state["hks"] for a in h.feed(ev.code, ev.value == 1, time.time())]
                for hk, act in acts:
                    sess = state["sess"]
                    if act == "start":
                        if sess:                                    # already recording via the other binding
                            hk.mode = "wait"; continue
                        if paused:
                            hk.mode = "wait"; overlay("paused"); continue
                        state["sess"] = Session(); overlay("rec"); sound("start")
                    elif act == "lock" and sess:
                        log("hands-free: recording until the hotkey is tapped again"); overlay("lock")
                    elif act == "cancel" and sess:
                        sess.cancel(); state["sess"] = None; overlay("paused" if paused else "idle")
                    elif act == "stop" and sess:
                        sess.released(); sess.release_at = time.time(); state["sess"] = None
                        jobs.put(sess); overlay("busy")
                    elif act == "repaste":
                        jobs.put("repaste")


trimmed = [time.time()]                                 # last trim (one at startup, then at most daily)


def trim_history(days=None, now=None):
    """Drop dictations (and saved failed-*.wav audio) older than `days` (settings "history_days"; 0 = forever)."""
    days = settings.get("history_days", 30) if days is None else days
    if not days: return
    cutoff = (now or datetime.datetime.now()) - datetime.timedelta(days=days)
    try:
        lines = open(LOG).readlines()
        keep = [l for l in lines if not _older(l, cutoff)]
        if len(keep) < len(lines): open(LOG, "w").writelines(keep)
    except FileNotFoundError:
        pass
    for f in glob.glob(os.path.join(os.path.dirname(LOG), "failed-*.wav")):
        if datetime.datetime.fromtimestamp(os.path.getmtime(f)) < cutoff: os.remove(f)


def _older(line, cutoff):
    try: return datetime.datetime.fromisoformat(line[:19]) < cutoff
    except ValueError: return False                     # not a dated line: keep it


def clear_history():
    open(LOG, "w").close()
    for f in glob.glob(os.path.join(os.path.dirname(LOG), "failed-*.wav")): os.remove(f)


if __name__ == "__main__":
    sys.exit(main())
