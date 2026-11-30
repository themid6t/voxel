"""dictd: hold-to-talk dictation. Transcribes each phrase at your pauses while you're still talking,
pastes the whole thing (lowercase) when you let go.

Env: DICTD_PRIMARY, DICTD_FALLBACK, DICTD_HOTKEY (default "ctrl+meta"), DICTD_PAUSE_MS, DICTD_OVERLAY(_POS)."""
import os, queue, selectors, subprocess, sys, threading, time, datetime
import evdev
import numpy as np
from evdev import ecodes as e
from core import SR, Segmenter, transcribe, join, wav_bytes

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


class Overlay:
    """The floating pill (overlay.py, separate process: a crash there never stops dictation)."""
    def __init__(self):
        self.p, self.lock, self.next_try = None, threading.Lock(), 0.0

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
                                              stdin=subprocess.PIPE)
                self.p.stdin.write(cmd.encode() + b"\n"); self.p.stdin.flush()
            except OSError:
                self.p = None


overlay = Overlay()


def notify(msg):
    subprocess.Popen(["notify-send", "-a", "dictd", "-i", "audio-input-microphone", "Dictation", msg])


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
        while (s := self.q.get()) is not None:
            self.texts.append(self._tx(s[2]))

    def _tx(self, pcm):
        global primary_down_until
        for url in filter(None, dict.fromkeys([self.backend, FALLBACK, PRIMARY])):
            try:
                text = transcribe(url, pcm)
                self.backend = url                                 # stick to what works for the rest of this dictation
                return text
            except Exception as ex:
                log(f"transcribe failed on {url}: {ex!r}")
                if url == PRIMARY:
                    primary_down_until = time.time() + PRIMARY_RETRY
        self.failed = True
        return ""

    def stop(self):
        """Key released: flush mic, send the tail, wait for every phrase. Returns final text."""
        self.mic.terminate(); self.reader.join(2)
        if (last := self.seg.finish()):
            self.q.put(last)
        self.q.put(None); self.worker.join()
        return join(self.texts).lower()

    def cancel(self):
        self.mic.terminate(); self.q.put(None)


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


def paste_worker(jobs, paster, held, state):
    """Finishes dictations in release order and pastes each only when no key is down and no new
    recording is running, so back-to-back dictations can't collide or overwrite each other."""
    while True:
        sess = jobs.get()
        text = sess.stop()
        took = time.time() - sess.release_at
        cls = ""
        if text:
            deadline = time.time() + 30
            while (held or state["sess"]) and time.time() < deadline:
                time.sleep(0.02)
            if held or state["sess"]:
                subprocess.run(["wl-copy", "--", text], timeout=5)
                notify("Keys still held: dictation left on the clipboard (Ctrl+V)")
                overlay("msg copied to clipboard: press ctrl+v")
            else:
                cls = paster.paste(text + " ")                     # trailing space: next dictation follows on
            log(f"{len(text)} chars, {sess.release_at - sess.t0:.1f}s audio, ready {took:.2f}s after release -> {cls or '?'}")
        if state["sess"] is None and not sess.failed:          # a new recording owns the pill otherwise
            overlay("idle" if text else "nope")       # heard nothing: red blip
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


def main():
    paster, sel, devs, held, jobs = Paster(), selectors.DefaultSelector(), {}, set(), queue.Queue()
    state = {"sess": None}
    threading.Thread(target=paste_worker, args=(jobs, paster, held, state), daemon=True).start()
    Segmenter(PAUSE_MS)                                              # load the VAD model now, not on first hold
    last_scan = 0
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
                chord = all(held & g for g in HOTKEY)
                sess = state["sess"]
                if sess is None and chord and held <= CHORD_KEYS:
                    state["sess"] = Session(); overlay("rec")
                elif sess is not None and ev.value == 1 and ev.code not in CHORD_KEYS:
                    if time.time() - sess.t0 < CANCEL_WINDOW:     # another shortcut (e.g. ctrl+meta+arrow)
                        sess.cancel(); state["sess"] = None; overlay("idle")
                elif sess is not None and not chord:
                    sess.release_at = time.time()
                    if sess.release_at - sess.t0 < MIN_HOLD:
                        sess.cancel(); overlay("idle")
                    else:
                        jobs.put(sess); overlay("busy")
                    state["sess"] = None


if __name__ == "__main__":
    sys.exit(main())
