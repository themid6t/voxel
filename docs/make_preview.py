"""Renders the README images from the real overlay code (no screenshots, nothing saved to your config):
  docs/styles.png   every style, recording, in a labelled grid
  docs/preview.gif  a few styles going idle -> recording -> transcribing -> idle
uv run docs/make_preview.py"""
import math, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
import overlay, styles
from PyQt6.QtCore import Qt, QRectF, QPoint
from PyQt6.QtGui import QImage, QPainter, QColor, QFont
from PyQt6.QtWidgets import QApplication

HERE = os.path.dirname(os.path.abspath(__file__))
BG, FG = QColor(22, 24, 31), QColor(200, 204, 214)
app = QApplication(sys.argv[:1])
pill = overlay.Pill(); pill.save = lambda *a, **k: None          # never write the user's overlay.json
pill.show()
g = QApplication.primaryScreen().geometry()
pill.anchor = QPoint(g.center().x(), g.center().y()); pill.place()  # floating = horizontal


def shot(cw, ch):
    img, r = pill.grab().toImage(), pill.pill_rect()[0]
    return img.copy(int(r.center().x() - cw / 2), int(r.center().y() - ch / 2), cw, ch)


def settle(state, n=30, voice=0):
    pill.command(state)
    for k in range(n):
        if state in ("rec", "lock"): pill.command(f"lvl {0.5 + 0.45 * abs(math.sin(voice + k / 3)):.2f}")
        pill.t += 0.016; pill.tick(); pill.grab()                     # grab() paints even offscreen


# ---- styles.png ----
names, cols, cw, ch = list(styles.STYLES), 4, 220, 90
rows = math.ceil(len(names) / cols)
sheet = QImage(cols * cw, rows * ch, QImage.Format.Format_ARGB32); sheet.fill(BG)
p = QPainter(sheet); f = QFont(); f.setPixelSize(12); p.setFont(f); p.setPen(FG)
for i, n in enumerate(names):
    pill.style, pill.st = n, {}; settle("idle", 5); settle("rec", 40, i)
    x, y = (i % cols) * cw, (i // cols) * ch
    p.drawImage(QRectF(x, y, cw, ch - 22), shot(cw, ch - 22))
    p.drawText(QRectF(x, y + ch - 24, cw, 18), Qt.AlignmentFlag.AlignCenter, n)
p.end(); sheet.save(os.path.join(HERE, "styles.png"))

# ---- preview.gif ----
pick, cw, ch = ["Current", "Ember Slim", "LED Row", "Halo", "Ember Line"], 180, 70
timeline = [("idle", 10), ("rec", 60), ("busy", 22), ("idle", 14)]
frames = [QImage(cw * len(pick), ch, QImage.Format.Format_ARGB32) for _ in range(sum(n for _, n in timeline))]
for img in frames: img.fill(BG)
for j, n in enumerate(pick):
    pill.style, pill.st = n, {}; settle("idle", 20); k = 0
    for state, count in timeline:
        pill.command(state)
        for c in range(count):
            if state == "rec": pill.command(f"lvl {0.45 + 0.5 * abs(math.sin(c / 4) * math.sin(c / 9 + j)):.2f}")
            for _ in range(3): pill.t += 0.016; pill.tick()       # 3 ticks per frame = ~20 fps
            pill.grab()
            q = QPainter(frames[k]); q.drawImage(j * cw, 0, shot(cw, ch)); q.end(); k += 1
with tempfile.TemporaryDirectory() as tmp:
    for k, img in enumerate(frames): img.save(os.path.join(tmp, f"{k:04d}.png"))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", "20", "-i", os.path.join(tmp, "%04d.png"), "-vf",
                    "split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none", "-loop", "0",
                    os.path.join(HERE, "preview.gif")], check=True)
print("wrote docs/styles.png and docs/preview.gif")
