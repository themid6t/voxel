"""Paste check in real windows (no human): konsole running `cat > file` (terminal path, Ctrl+Shift+V) and
kate (normal path, Ctrl+V, then Ctrl+S). Aborts if the target window didn't get focus, so nothing lands elsewhere."""
import os, subprocess, time
import evdev
from evdev import ecodes as e
from voxel import Paster

OUT = "/tmp/claude-1000/voxel-paste"
os.makedirs(OUT, exist_ok=True)
kd = lambda *a: subprocess.run(["kdotool", *a], capture_output=True, text=True).stdout.strip()


def focus(cls, proc):
    for _ in range(50):
        ids = [w for w in kd("search", "--class", cls).split() if w]
        if ids:
            kd("windowactivate", ids[-1]); time.sleep(0.4)
            if kd("getwindowclassname", kd("getactivewindow")).lower() == cls:
                return True
        time.sleep(0.2)
    proc.kill(); raise SystemExit(f"could not focus {cls}; aborted before pasting")


p = Paster(); time.sleep(1)                     # let KWin register the virtual keyboard
text = "voxel paste test, lowercase only. no enter pressed"

# terminal path
f1 = f"{OUT}/konsole.txt"; open(f1, "w").close()
k = subprocess.Popen(["konsole", "--separate", "-e", "sh", "-c", f"stty -icanon; cat > {f1}"])
focus("org.kde.konsole", k)
print("konsole class detected by paster:", p.paste(text)); time.sleep(0.5)
k.kill(); time.sleep(0.5)

# normal path
f2 = f"{OUT}/kate.txt"; open(f2, "w").close()
kt = subprocess.Popen(["kate", "--new", f2])
focus("org.kde.kate", kt)
print("kate class detected by paster:", p.paste(text)); time.sleep(0.3)
ui = evdev.UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_S]}, name="voxel-test-save"); time.sleep(0.8)
for k_, v in [(e.KEY_LEFTCTRL, 1), (e.KEY_S, 1), (e.KEY_S, 0), (e.KEY_LEFTCTRL, 0)]:
    ui.write(e.EV_KEY, k_, v); ui.syn(); time.sleep(0.02)
time.sleep(0.8); kt.kill()

for f in (f1, f2):
    got = open(f).read()
    print(f, repr(got)); assert got.strip() == text, f"paste into {f} failed"
print("paste OK in terminal and editor")
