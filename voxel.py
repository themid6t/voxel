"""voxel: hold-to-talk dictation. Transcribes each phrase at your pauses while you're still talking,
pastes the whole thing when you let go. Casing (lower by default), Enter and the trailing space follow per-app rules
(settings "apps"), decided at paste time from the target window's class. Voice commands: "new line",
"new paragraph", "scratch that", and "send it" / "press enter" at the end (see text.py).

Overlay protocol additions (the rest is in overlay.py's docstring):
  to the pill (stdin):    partial <text so far, one line, newlines as " ⏎ "; empty = clear>
                          | stats <json: words_today, words_week, words_all, dictations_today, minutes_saved_today,
                                   history_days>   (sent after each dictation and on "stats")
  from the pill (stdout): fix <json {"old": ..., "new": ...}> | stats | open stats | commands on | commands off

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
# per-app rules: window-class substring (case-insensitive, first match wins) -> enter, case (lower|sentence|as-is), space
APPS = {"thunderbird": {"case": "sentence"}}             # e.g. "konsole": {"enter": false} opts an app out of Enter
settings = {"fillers": True, "numbers": True, "media": True, "sounds": False, "enter": False, "history_days": 30,
            "commands": True, "apps": APPS,          # persisted; toggled from the pill's right-click menu
            # experimental "only my voice" (speaker.py): off by default; thresholds tuned from real samples
            "voice_filter": False, "voice_match": 0.38, "voice_quieter": 18.0, "voice_samples": False}
DEFAULTS = dict(settings, keys=KEYS)


def _valid(k, v):
    """settings.json is hand-editable: a value of the wrong type falls back to its default."""
    if k == "keys": return isinstance(v, dict) and all(isinstance(a, str) and isinstance(b, str) for a, b in v.items())
    if k == "history_days": return type(v) is int and v >= 0
    if k in ("voice_match", "voice_quieter"): return type(v) in (int, float)
    if k == "apps": return isinstance(v, dict) and all(isinstance(r, dict) for r in v.values())
    return type(v) is bool if isinstance(DEFAULTS.get(k), bool) else True


try:
    _saved = json.load(open(SETTINGS))
    _saved = _saved if isinstance(_saved, dict) else {}
except Exception:
    _saved = {}
_bad = [k for k, v in _saved.items() if not _valid(k, v)]
if _bad: log(f"settings.json: wrong type for {', '.join(_bad)}; using defaults for those")
settings.update({k: v for k, v in _saved.items() if k not in _bad})
settings["keys"] = {**KEYS, **settings.get("keys", {})}


def save_settings():
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    with open(SETTINGS + ".tmp", "w") as f: json.dump(settings, f, indent=1)
    os.replace(SETTINGS + ".tmp", SETTINGS)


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
last_text = ""                                          # last dictation as pasted
last_unfiltered = ""                                    # last dictation incl. phrases the voice filter dropped ("" if none)
last_raw = ""                                           # ... as the model wrote it (re-paste re-renders it per app); "" after a fix
live_lock = threading.Lock()                            # a session's live text can't land after it lost the pill


def copy(text):
    """Clipboard via stdin (not argv: /proc/*/cmdline); --sensitive keeps it out of Klipper's saved history."""
    subprocess.run(["wl-copy", "--sensitive"], input=text.encode(), timeout=5)


def flat(text):
    """One line for the pill and history.log: newlines shown as ⏎."""
    return " ".join(text.replace("\n", " ⏎ ").split())


def app_rule(cls):
    apps = settings.get("apps")
    return next((r for k, r in (apps.items() if isinstance(apps, dict) else ())
                 if k and isinstance(r, dict) and k.lower() in cls.lower()), {})


def render(raw, cls, verbatim=False, enter=None):
    """Raw model text -> (text to paste, press enter) for window class `cls`. verbatim: text the user already fixed,
    so only Enter / space / terminal rules apply. Enter: the menu's "Press Enter after pasting" is the master switch
    (`enter` overrides it, e.g. False for re-paste); an app rule `"enter": false` opts that app out. Saying "send it"
    presses Enter once even with the switch off, except in terminals.
    Terminals: always one line; Enter only when the switch is on (server text can't carry newlines, see core.safe_text)."""
    rule = app_rule(cls)
    text, said = (raw, False) if verbatim else textfx.render(raw, rule.get("case", "lower"), settings["fillers"],
                                                             settings["numbers"], settings.get("commands", True))
    master = settings.get("enter", False) if enter is None else enter
    auto = bool(master and rule.get("enter", True))
    if cls in TERMINALS:          # a newline would run the command; "send it" (server-decided text) never presses Enter
        return " ".join(text.split()), auto
    return text, bool(said or auto)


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
            except (OSError, ValueError):
                self.p = None

    def settings_line(self):
        return "settings " + json.dumps(dict(settings, paused=paused, has_last=bool(last_text),
                                             has_unfiltered=bool(last_unfiltered)))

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


_vf = None


def voice_filter():
    """The experimental voice filter (speaker.py), loaded once; None if there's no voice print yet."""
    global _vf
    try:
        import speaker
        if _vf is None or (_vf.match, _vf.quieter) != (settings["voice_match"], settings["voice_quieter"]):
            _vf = speaker.Filter(settings["voice_match"], settings["voice_quieter"])
            if _vf.ready(): speaker.extractor()                       # load the model now, not mid-dictation
        return _vf if _vf.ready() else None
    except Exception as ex:
        log(f"voice filter unavailable: {ex!r}"); return None


def save_sample(pcm, keep, score, lv, text=""):
    """Data collection for tuning the voice filter (setting voice_samples): each phrase as a private wav, plus a line
    in index.tsv (file, verdict, score, level, seconds, transcript) to label whose voice it was later."""
    d = os.path.join(os.path.dirname(LOG), "voice-samples"); os.makedirs(d, mode=0o700, exist_ok=True)
    sc = "na" if score is None else f"{score:.2f}"
    name = f"{datetime.datetime.now():%m%d-%H%M%S-%f}_{'keep' if keep else 'drop'}_{sc}_{lv:.0f}dB.wav"
    with open(os.path.join(d, "index.tsv"), "a") as f:
        f.write(f"{name}\t{'keep' if keep else 'drop'}\t{sc}\t{lv:.1f}\t{len(pcm) / SR:.1f}\t{flat(text)}\n")
    os.chmod(os.path.join(d, "index.tsv"), 0o600)
    open(os.path.join(d, name), "wb").write(wav_bytes(pcm)); os.chmod(os.path.join(d, name), 0o600)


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
        self.live = True                                      # owns the pill's live text until released
        # voice_filter: drop phrases that aren't you. voice_samples alone: shadow mode, score + save, never drop
        self.vf = voice_filter() if settings.get("voice_filter") or settings.get("voice_samples") else None
        self.enforce = bool(settings.get("voice_filter"))
        self.all_texts, self.dropped = [], 0                  # every phrase, kept or dropped by the voice filter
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
            if getattr(self, "vf", None):      # check the voice while the phrase is being transcribed: no added wait
                res = {}
                t = threading.Thread(target=lambda pcm=s[2]: res.update(r=self.vf.keep(pcm))); t.start()
                text = self._tx(s[2]); t.join()
                keep, score, lv = res.get("r", (True, None, 0.0))
                if settings.get("voice_samples"): save_sample(s[2], keep, score, lv, text)
                if not getattr(self, "enforce", True): keep = True   # shadow mode: the verdict is only recorded
                log(f"voice filter: {'kept' if keep else 'DROPPED'}{'' if getattr(self, 'enforce', True) else ' (shadow)'} {len(s[2]) / SR:.1f}s phrase, "
                    f"match {'-' if score is None else f'{score:.2f}'}, level {lv:.1f} dB")
                self.all_texts.append(text)
                if not keep: self.dropped += 1; continue
                self.texts.append(text)
            else:
                self.texts.append(self._tx(s[2]))
            if self.live:
                shown = flat(textfx.render(join(self.texts), "lower", settings["fillers"], settings["numbers"],
                                           settings.get("commands", True))[0])
                with live_lock:
                    if self.live: overlay("partial " + shown)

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
        """Key released: flush mic, send the tail, wait for every phrase. Returns the raw joined text (casing,
        clean-up and commands happen at paste time, per target app)."""
        self.mic.terminate(); self.reader.join(2)
        if (last := self.seg.finish()):
            self.q.put(last)
        self.q.put(None); self.worker.join()
        for c in self.conns.values(): c.close()
        return join(self.texts)

    def unfiltered(self):
        """The dictation with the phrases the voice filter dropped put back ("" if it dropped nothing)."""
        return join(self.all_texts) if getattr(self, "dropped", 0) else ""

    def mic_problem(self):
        """'muted' if the mic gave (near) digital silence for 2s+, 'loud' if it clipped a lot, else None."""
        if self.samples >= 2 * SR and self.loudest < -75: return "muted"
        if self.samples and self.clipped / self.samples > 0.002: return "loud"
        return None

    def released(self):
        """Recording is over (paste or cancel): music can play again right away, before transcription ends."""
        with live_lock: self.live = False
        if self.media: self.media.resume(); self.media = None

    def cancel(self):
        self.released(); overlay("partial ")
        self.mic.terminate(); self.q.put(None)
        threading.Thread(target=lambda: (self.worker.join(), [c.close() for c in self.conns.values()]), daemon=True).start()


class Paster:
    def __init__(self):
        self.ui = evdev.UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_V, e.KEY_ENTER]}, name=VKBD_NAME)

    def _chord(self, *keys):
        for k in keys: self.ui.write(e.EV_KEY, k, 1); self.ui.syn(); time.sleep(0.008)
        for k in reversed(keys): self.ui.write(e.EV_KEY, k, 0); self.ui.syn(); time.sleep(0.008)

    def window(self):
        """Active window's class, lowercase ("" if unknown)."""
        try:
            wid = subprocess.run(["kdotool", "getactivewindow"], capture_output=True, text=True, timeout=1).stdout.strip()
            return subprocess.run(["kdotool", "getwindowclassname", wid], capture_output=True, text=True,
                                  timeout=1).stdout.strip().lower()
        except Exception:
            return ""

    def paste(self, text, cls=None):
        copy(text)                                                # stays on the clipboard as a backup
        cls = self.window() if cls is None else cls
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
    def put(text, cls, enter):
        """Paste for window class `cls` (rules from render): Enter after it, else a trailing space unless the app
        says "space": false, so the next dictation follows on."""
        space = not (enter or text.endswith("\n")) and app_rule(cls).get("space", True)
        if text: paster.paste(text + (" " if space else ""), cls)
        if enter: paster.enter()                               # send it: chat boxes, terminals, search bars

    while True:
        sess = jobs.get()
        try: paste_job(sess, put, paster, held, state)
        except Exception as ex:
            log(f"paste job failed: {ex!r}"); overlay("nope")


def paste_job(sess, put, paster, held, state):
    global last_text, last_raw, last_unfiltered
    if sess == "repaste-unfiltered":
        if last_unfiltered and wait_keys_free(held, state, 5):
            cls = paster.window(); text, enter = render(last_unfiltered, cls, enter=False)
            put(text, cls, enter); log(f"pasted last dictation without the voice filter -> {cls or '?'}")
        return
    if sess == "repaste":
        if last_text and wait_keys_free(held, state, 5):
            cls = paster.window()     # the target app's rules; Enter only from its rule or a spoken "send it"
            text, enter = render(last_raw or last_text, cls, verbatim=not last_raw, enter=False)
            put(text, cls, enter)
            log(f"re-pasted last dictation -> {cls or '?'}")
        return
    raw = sess.stop()
    took = time.time() - sess.release_at
    unf = sess.unfiltered() if hasattr(sess, "unfiltered") else ""
    if unf or last_unfiltered:
        last_unfiltered = unf; overlay(overlay.settings_line())      # enables/disables "paste without filter"
    cls, text, enter = "", "", False
    if raw:
        if not wait_keys_free(held, state):
            text = render(raw, "")[0]
            if text:
                copy(text)
                notify("Keys still held: dictation left on the clipboard (Ctrl+V)")
                overlay("msg copied to clipboard: press ctrl+v")
        else:
            cls = paster.window()
            text, enter = render(raw, cls)
            put(text, cls, enter)
    if text:
        if not last_text:
            last_text = text; overlay(overlay.settings_line())  # enables "paste last" in the menu
        last_text, last_raw = text, raw
        overlay("last " + flat(text)); sound("stop")
        log(f"{len(text)} chars, {sess.release_at - sess.t0:.1f}s audio, ready {took:.2f}s after release -> {cls or '?'}")
    problem = sess.mic_problem()
    if problem: log(f"mic {problem}: loudest {sess.loudest:.0f} dBFS, clipped {sess.clipped} samples")
    if state["sess"] is None and not sess.failed:          # a new recording owns the pill otherwise
        if problem == "muted" and not text:
            overlay("msg mic muted? nothing came through")
        elif problem == "loud":
            overlay("msg mic too loud: lower input volume")
        else:
            if not text and not enter and unf:
                overlay("msg only other voices heard (menu: paste without filter)")
            else:
                overlay(("paused" if paused else "idle") if text or enter else "nope")   # heard nothing: red blip
    if sess.failed:   # keep the audio so nothing said is lost
        wav = os.path.join(os.path.dirname(LOG), f"failed-{datetime.datetime.now():%Y%m%d-%H%M%S}.wav")
        os.makedirs(os.path.dirname(wav), exist_ok=True)
        open(wav, "wb").write(wav_bytes(sess.seg.pcm)); os.chmod(wav, 0o600)
        overlay("msg servers unreachable: audio saved")
        notify("Transcription failed on both servers" + ("; partial text pasted" if text else "") + f". Audio saved: {wav}")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    if time.time() - trimmed[0] > 86400: trim_history(); trimmed[0] = time.time()
    with hist_lock, open(LOG, "a") as f:
        f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')}\t{sess.release_at - sess.t0:.1f}s\t"
                f"{took:.2f}s\t{flat(cls) or '-'}\t{flat(text)}\n")     # time, audio, wait, app, text
    overlay("stats " + json.dumps(stats()))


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
    os.umask(0o077)                                                  # history, words, stats: yours only
    paster, sel, devs, held, jobs = Paster(), selectors.DefaultSelector(), {}, set(), queue.Queue()
    state = {"sess": None}
    threading.Thread(target=paste_worker, args=(jobs, paster, held, state), daemon=True).start()
    Segmenter(PAUSE_MS)                                              # load the VAD model now, not on first hold
    if not os.path.exists(textfx.WORDS_PATH):
        os.makedirs(os.path.dirname(textfx.WORDS_PATH), exist_ok=True)
        open(textfx.WORDS_PATH, "w").write(textfx.template())
    if "apps" not in _saved or "commands" not in _saved: save_settings()     # show the new keys in settings.json
    trim_history(); make_sounds()

    def on_menu(cmd):
        global paused, last_text, last_raw
        if cmd in ("pause", "resume"):
            paused = cmd == "pause"
            if state["sess"] is None: overlay("paused" if paused else "idle")
        elif cmd.split(" ")[0] in ("fillers", "numbers", "media", "sounds", "enter", "commands") and " " in cmd:
            k, v = cmd.split()
            settings[k] = v in ("keep", "on"); save_settings()
        elif cmd == "repaste":
            jobs.put("repaste"); return
        elif cmd == "repaste unfiltered":
            jobs.put("repaste-unfiltered"); return
        elif cmd.startswith("fix "):
            d = json.loads(cmd[4:]); fix(str(d["old"]), str(d["new"])); return
        elif cmd == "stats":
            overlay("stats " + json.dumps(stats())); return
        elif cmd == "open stats":
            subprocess.Popen(["xdg-open", stats_page()]); return
        elif cmd in ("voicefilter on", "voicefilter off"):
            settings["voice_filter"] = cmd.endswith("on"); save_settings()
            if settings["voice_filter"] and not voice_filter():
                overlay("msg no voice print yet: run speaker.py enroll")
        elif cmd.startswith("history ") and cmd.split()[1].isdigit():
            settings["history_days"] = int(cmd.split()[1]); save_settings(); trim_history()
        elif cmd == "clear history":
            clear_history(); last_text = last_raw = ""; overlay("last "); overlay("msg history cleared")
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
                        state["sess"] = Session(); overlay("rec"); overlay("partial "); sound("start")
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
hist_lock = threading.RLock()                           # history.log: append, trim, clear and fix run on different threads


def fix(old, new):
    """The pill's "fix last dictation": `new` becomes the last text (clipboard, so Ctrl+Meta+V pastes it), replaces
    `old` in history.log, and each changed 1-3 word span is learned as a word-list rule."""
    global last_text, last_raw
    text = re.sub(r"[ \t]*⏎[ \t]*", "\n", new).strip()
    if not text: return []
    last_text, last_raw = text, ""
    copy(text)
    fix_history(old, text)
    learned = textfx.add_rules(textfx.learn(old, new))
    log(f"fixed last dictation; learned {len(learned)} rule(s)")
    overlay("msg fixed" + (" · learned: " + ", ".join(f"{w} => {r}" for w, r in learned) if learned else ""))
    overlay("last " + flat(text))
    return learned


def fix_history(old, new):
    """Replace the text of the most recent history line whose text is `old` (whitespace-insensitive)."""
    with hist_lock:
        try: lines = open(LOG, encoding="utf-8").readlines()
        except FileNotFoundError: return False
        for i in range(len(lines) - 1, -1, -1):
            p = lines[i].rstrip("\n").split("\t")
            if len(p) in (4, 5) and flat(p[-1]) == flat(old):
                lines[i] = "\t".join(p[:-1] + [flat(new)]) + "\n"
                open(LOG + ".tmp", "w", encoding="utf-8").writelines(lines); os.replace(LOG + ".tmp", LOG)
                return True
        return False


def history_rows():
    """[(datetime, audio s, ready s, text, app)] for every dictation in history.log that pasted something.
    Lines are time, audio, wait, [app,] text; the app column was added on 2026-12-01 (older lines: app "")."""
    with hist_lock:
        try: lines = open(LOG, encoding="utf-8").readlines()
        except FileNotFoundError: return []
    rows = []
    for l in lines:
        p = l.rstrip("\n").split("\t")
        try:
            if len(p) in (4, 5) and p[-1].strip():
                app = p[3] if len(p) == 5 and p[3] != "-" else ""
                rows.append((datetime.datetime.fromisoformat(p[0]), float(p[1].rstrip("s")), float(p[2].rstrip("s")), p[-1], app))
        except ValueError:
            pass
    return rows


def nwords(text): return len(re.findall(r"\w+(?:'\w+)*", text))


TYPING_WPM = 40


def stats(rows=None, now=None):
    """Counts for the pill. "all" = everything still in history (it's trimmed to history_days).
    Minutes saved = typing time at TYPING_WPM - speaking time - waiting time, never negative.
    ponytail: re-reads all of history.log each time (30 days is small); keep a running total if it ever lags."""
    rows, now = history_rows() if rows is None else rows, now or datetime.datetime.now()
    today = [r for r in rows if r[0].date() == now.date()]
    week = [r for r in rows if r[0].date() > now.date() - datetime.timedelta(days=7)]
    words = lambda rs: sum(nwords(r[3]) for r in rs)
    saved = words(today) / TYPING_WPM - sum(r[1] + r[2] for r in today) / 60
    return {"words_today": words(today), "words_week": words(week), "words_all": words(rows),
            "dictations_today": len(today), "minutes_saved_today": round(max(0.0, saved), 1),
            "history_days": settings.get("history_days", 30)}


ACCENTS = {"Red": "#ff4646", "Amber": "#ffb03c", "White": "#e8e8ec", "Blue": "#4c8dff", "Green": "#3ddc84"}


def stats_page(now=None):
    """Write ~/.local/share/voxel/stats.html from the stats_page.html template (data embedded as JSON; private, 0600)."""
    rows, now = history_rows(), now or datetime.datetime.now()
    try: rules = [l.split("=>", 1) for l in open(textfx.WORDS_PATH, encoding="utf-8") if "=>" in l and not l.lstrip().startswith("#")]
    except FileNotFoundError: rules = []
    texts = "\n".join(r[3] for r in rows)
    fixes = sorted(([w.strip(), r.strip(), len(re.findall(rf"(?i)(?<!\w){re.escape(r.strip())}(?!\w)", texts))]
                    for w, r in rules if r.strip()), key=lambda f: -f[2])[:12]
    try: accent = ACCENTS.get(json.load(open(os.path.expanduser("~/.config/voxel/overlay.json"))).get("accent"), ACCENTS["Red"])
    except Exception: accent = ACCENTS["Red"]
    data = {"now": now.isoformat(timespec="seconds"), "accent": accent, "typing_wpm": TYPING_WPM,
            "history_days": settings.get("history_days", 30), "fixes": fixes,
            "rows": [[t.isoformat(timespec="seconds"), a, w, app, text, nwords(text)] for t, a, w, text, app in rows]}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")      # can't close the <script> early
    page = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "stats_page.html"), encoding="utf-8").read()
    path = os.path.join(os.path.dirname(LOG), "stats.html")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write(page.replace("__DATA__", blob)); os.chmod(path, 0o600)
    return path


def trim_history(days=None, now=None):
    """Drop dictations (and saved failed-*.wav audio) older than `days` (settings "history_days"; 0 = forever)."""
    days = settings.get("history_days", 30) if days is None else days
    if not days: return
    cutoff = (now or datetime.datetime.now()) - datetime.timedelta(days=days)
    try:
        with hist_lock:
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
    with hist_lock: open(LOG, "w").close()
    for f in glob.glob(os.path.join(os.path.dirname(LOG), "failed-*.wav")): os.remove(f)


if __name__ == "__main__":
    sys.exit(main())
