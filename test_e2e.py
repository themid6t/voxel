"""Full-path check of the running service (no human): recordings are played into a temporary virtual mic,
Ctrl+Meta is 'held' by a virtual keyboard, and the service must paste the text into a kate window.
Audio starts the instant the hotkey goes down (first-word clipping), and with two recordings the second hold starts
0.3s after the first release (back-to-back ordering). The default mic is restored afterwards.
E2E_LOCK=1: double-tap to lock hands-free, play the recording with no keys held, tap to stop.
uv run test_e2e.py <recording> [second_recording]"""
import os, subprocess, sys, time
import evdev
from evdev import ecodes as e

recs = sys.argv[1:]
# unique file per run: a reused name lets kate offer swap-file recovery / restore old text (made runs flaky)
out = f"/tmp/claude-1000/dictd-paste/e2e-{os.getpid()}-{int(time.time())}.txt"
os.makedirs(os.path.dirname(out), exist_ok=True); open(out, "w").close()
for pid in subprocess.run(["pgrep", "-f", "kate --new /tmp/claude-1000/dictd-paste/"], capture_output=True, text=True).stdout.split():
    os.kill(int(pid), 9)                                      # stray test kate from an earlier run (never the user's)
LOCK = os.environ.get("E2E_LOCK") == "1"
sh = lambda *a: subprocess.run(a, capture_output=True, text=True).stdout.strip()
kd = lambda *a: sh("kdotool", *a)
wavs = []
for i, r in enumerate(recs):
    w = f"/tmp/claude-1000/dictd-paste/in{i}.wav"; subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", r, w]); wavs.append(w)

orig_src = sh("pactl", "get-default-source")
mod = sh("pactl", "load-module", "module-null-sink", "sink_name=dictdtest")
kate = None
try:
    sh("pactl", "set-default-source", "dictdtest.monitor")
    ui = evdev.UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTMETA, e.KEY_S, e.KEY_A]}, name="dictd-e2e-test")
    kate = subprocess.Popen(["kate", "--new", out])
    time.sleep(12)                                            # kate up + service rescans keyboards (10s)
    wid = kd("search", "--class", "org.kde.kate").split()[-1]; kd("windowactivate", wid); time.sleep(0.5)
    assert kd("getwindowclassname", kd("getactivewindow")) == "org.kde.kate", "kate not focused; aborted"
    def press(): [(ui.write(e.EV_KEY, k, 1), ui.syn(), time.sleep(0.01)) for k in (e.KEY_LEFTCTRL, e.KEY_LEFTMETA)]
    def release(): [(ui.write(e.EV_KEY, k, 0), ui.syn(), time.sleep(0.01)) for k in (e.KEY_LEFTMETA, e.KEY_LEFTCTRL)]
    for w in wavs:
        if LOCK:                                              # tap, tap -> hands-free; speak; tap -> stop
            press(); time.sleep(0.08); release(); time.sleep(0.15); press(); time.sleep(0.08); release()
            subprocess.run(["paplay", "--device=dictdtest", w]); time.sleep(0.2)
            press(); time.sleep(0.08); release()
        else:
            press()
            subprocess.run(["paplay", "--device=dictdtest", w])  # no gap: tests first-word clipping
            time.sleep(0.2); release()
        time.sleep(0.3)                                       # next hold starts before the first paste lands
    time.sleep(8)
    for k, v in [(e.KEY_LEFTCTRL, 1), (e.KEY_S, 1), (e.KEY_S, 0), (e.KEY_LEFTCTRL, 0)]:
        ui.write(e.EV_KEY, k, v); ui.syn(); time.sleep(0.02)
    time.sleep(1)
finally:
    sh("pactl", "set-default-source", orig_src); sh("pactl", "unload-module", mod)
    for pid in subprocess.run(["pgrep", "-f", out], capture_output=True, text=True).stdout.split():
        if int(pid) != os.getpid(): os.kill(int(pid), 9)   # kate.kill() alone leaves the window open
got = open(out).read()
print("pasted:", repr(got))
print(sh("tail", f"-{len(recs)}", os.path.expanduser("~/.local/share/dictd/history.log")))
assert got.strip(), "nothing pasted"
