"""dictd: hold-to-talk dictation. Transcribes each phrase at your pauses while you're still talking,
pastes the whole thing (lowercase) when you let go.

Env: DICTD_PRIMARY, DICTD_FALLBACK, DICTD_HOTKEY (default "ctrl+meta"), DICTD_PAUSE_MS, DICTD_OVERLAY(_POS)."""
import os, json, queue, re, selectors, subprocess, sys, threading, time, datetime
import evdev
import numpy as np
from evdev import ecodes as e
from core import SR, Segmenter, Conn, join, wav_bytes
import text as textfx

PRIMARY = os.environ.get("DICTD_PRIMARY", "http://localhost:8000/v1")      # OpenAI-compatible STT server
FALLBACK = os.environ.get("DICTD_FALLBACK", "")                            # optional second server
PAUSE_MS = int(os.environ.get("DICTD_PAUSE_MS", "500"))   # bench.py: best speed/accuracy balance on real recordings
MIN_HOLD = 0.3                    # shorter presses are accidental taps: ignored
CANCEL_WINDOW = 1.0               # extra key within this long after start = another shortcut -> cancel; later: ignored
PRIMARY_RETRY = 60                # after the primary fails, use the fallback first for this many seconds
LOG = os.path.expanduser("~/.local/share/dictd/history.log")
GROUPS = {"ctrl": {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}, "meta": {e.KEY_LEFTMETA, e.KEY_RIGHTMETA},
          "alt": {e.KEY_LEFTALT, e.KEY_RIGHTALT}, "shift": {e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT}}
HOTKEY = [GROUPS[k] for k in os.environ.get("DICTD_HOTKEY", "ctrl+meta").split("+")]
CHORD_KEYS = set().union(*HOTKEY)
TERMINALS = {"kitty", "konsole", "org.kde.konsole", "alacritty", "foot", "footclient", "wezterm",
             "org.wezfurlong.wezterm", "ghostty", "com.mitchellh.ghostty", "xterm", "yakuake",
             "gnome-terminal-server", "org.gnome.terminal", "tilix", "terminator", "warp", "st"}
VKBD_NAME = "dictd-virtual-keyboard"


def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


primary_down_until = 0.0


SETTINGS = os.path.expanduser("~/.config/dictd/settings.json")
settings = {"fillers": True, "numbers": True, "media": True}          # persisted; toggled from the pill's right-click menu
try:
    settings.update(json.load(open(SETTINGS)))
except Exception:
    pass
paused = False                                          # not persisted: a restart always comes back listening
last_text = ""


class Overlay:
    """The floating pill (overlay.py, separate process: a crash there never stops dictation).
    Its right-click menu talks back on its stdout; on_menu handles those lines."""
    def __init__(self):
        self.p, self.lock, self.next_try, self.on_menu = None, threading.Lock(), 0.0, None

    def __call__(self, cmd):
        if os.environ.get("DICTD_OVERLAY", "1") == "0":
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
    subprocess.Popen(["notify-send", "-a", "dictd", "-i", "audio-input-microphone", "Dictation", msg])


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
        self.reader = threading.Thread(target=self._read, daemon=True); self.reader.start()
        self.worker = threading.Thread(target=self._work, daemon=True); self.worker.start()

    def _read(self):
        while chunk := self.mic.stdout.read(3200):                 # 100 ms
            a = np.frombuffer(chunk, np.int16).astype(np.float32)
            db = 10 * np.log10(np.mean(a * a) / 32768 ** 2 + 1e-10)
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

    def released(self):
        """Recording is over (paste or cancel): music can play again right away, before transcription ends."""
        if self.media: self.media.resume(); self.media = None

    def cancel(self):
        self.released()
        self.mic.terminate(); self.q.put(None)
        threading.Thread(target=lambda: (self.worker.join(), [c.close() for c in self.conns.values()]), daemon=True).start()


class Paster:
    def __init__(self):
        self.ui = evdev.UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_V]}, name=VKBD_NAME)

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


def keyboards():
    devs = {}
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
            caps = d.capabilities().get(e.EV_KEY, [])
            if d.name != VKBD_NAME and e.KEY_LEFTCTRL in caps and e.KEY_A in caps:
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
                cls = paster.paste(text + " ")                     # trailing space: next dictation follows on
            if not last_text:
                last_text = text; overlay(overlay.settings_line())  # enables "paste last" in the menu
            last_text = text
            log(f"{len(text)} chars, {sess.release_at - sess.t0:.1f}s audio, ready {took:.2f}s after release -> {cls or '?'}")
        if state["sess"] is None and not sess.failed:          # a new recording owns the pill otherwise
            overlay(("paused" if paused else "idle") if text else "nope")   # heard nothing: red blip
        if sess.failed:   # keep the audio so nothing said is lost
            wav = os.path.join(os.path.dirname(LOG), f"failed-{datetime.datetime.now():%Y%m%d-%H%M%S}.wav")
            os.makedirs(os.path.dirname(wav), exist_ok=True)
            open(wav, "wb").write(wav_bytes(sess.seg.pcm))
            overlay("msg servers unreachable: audio saved")
            notify("Transcription failed on both servers" + ("; partial text pasted" if text else "") + f". Audio saved: {wav}")
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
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
      Esc in hands-free ..... cancel.     V within CANCEL_WINDOW of chord press -> cancel + repaste.
      other key within CANCEL_WINDOW -> cancel (it was some other ctrl+meta shortcut); later: ignored."""
    def __init__(self, groups):
        self.groups, self.keys = groups, set().union(*groups)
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
            # (no Esc here: ctrl+meta+esc is KDE's "Kill Window" and KWin grabs it)
            if other and t - self.t0 < CANCEL_WINDOW:
                self.mode = "wait"; return ["cancel", "repaste"] if code == e.KEY_V else ["cancel"]
            if was and not now:
                if t - self.t0 >= MIN_HOLD:
                    self.mode, self.tap_end = "idle", -9.0; return ["stop"]
                if self.second:
                    self.mode, self.tap_end = "locked", -9.0; return ["lock"]
                self.mode, self.tap_end = "idle", t; return ["cancel"]
        elif m == "locked":
            if other and code == e.KEY_ESC:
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
    trim_history()

    def on_menu(cmd):
        global paused
        if cmd in ("pause", "resume"):
            paused = cmd == "pause"
            if state["sess"] is None: overlay("paused" if paused else "idle")
        elif cmd.split(" ")[0] in ("fillers", "numbers", "media") and " " in cmd:
            k, v = cmd.split()
            settings[k] = v in ("keep", "on")
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True); json.dump(settings, open(SETTINGS, "w"))
        elif cmd == "repaste":
            jobs.put("repaste"); return
        else:
            return
        log(f"menu: {cmd}"); overlay(overlay.settings_line())
    overlay.on_menu = on_menu

    hk, last_scan = Hotkey(HOTKEY), 0
    overlay("idle")
    log(f"dictd ready: hotkey={os.environ.get('DICTD_HOTKEY', 'ctrl+meta')} pause={PAUSE_MS}ms primary={PRIMARY}")
    while True:
        if time.time() - last_scan > 10 and state["sess"] is None:          # pick up plugged-in keyboards
            for p, d in keyboards().items():
                if p not in devs:
                    devs[p] = d; sel.register(d, selectors.EVENT_READ)
                else:
                    d.close()
            last_scan = time.time()
        sess = state["sess"]
        if hk.mode == "locked" and sess and sess.seg.silent_for() > LOCK_SILENCE_STOP:
            log("hands-free: no speech for a minute, stopping"); hk.mode = "idle"
            sess.released(); sess.release_at = time.time(); state["sess"] = None; jobs.put(sess); overlay("busy")
        for key, _ in sel.select(timeout=1):
            d = key.fileobj
            try:
                events = list(d.read())
            except OSError:                                         # unplugged
                sel.unregister(d); devs.pop(d.path, None); continue
            for ev in events:
                if ev.type != e.EV_KEY or ev.value == 2:
                    continue
                (held.add if ev.value else held.discard)(ev.code)
                for act in hk.feed(ev.code, ev.value == 1, time.time()):
                    sess = state["sess"]
                    if act == "start":
                        if paused:
                            hk.mode = "wait"; overlay("paused"); continue
                        state["sess"] = Session(); overlay("rec")
                    elif act == "lock" and sess:
                        log("hands-free: recording until the hotkey is tapped again"); overlay("lock")
                    elif act == "cancel" and sess:
                        sess.cancel(); state["sess"] = None; overlay("paused" if paused else "idle")
                    elif act == "stop" and sess:
                        sess.released(); sess.release_at = time.time(); state["sess"] = None
                        jobs.put(sess); overlay("busy")
                    elif act == "repaste":
                        jobs.put("repaste")


HISTORY_KEEP = 5000     # lines


def trim_history():
    try:
        lines = open(LOG).readlines()
        if len(lines) > HISTORY_KEEP:
            open(LOG, "w").writelines(lines[-HISTORY_KEEP:])
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    sys.exit(main())
