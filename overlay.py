"""dictd overlay: a small floating pill that never takes focus or clicks.
  idle -> tiny dim lozenge     rec -> black pill, white bars following your voice
  busy -> pulsing dots         msg <text> -> short note, then back to idle
dictd starts this and writes one command per line to its stdin: idle | rec | lvl <0..1> | busy | msg <text>.
Try it alone: uv run overlay.py --demo
Env: DICTD_OVERLAY_POS = bottom (default, bottom-centre above the panel) | right (right edge, middle)."""
import math, os, random, sys, time
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")   # Wayland apps can't place their own windows; XWayland can
from PyQt6.QtCore import Qt, QTimer, QSocketNotifier, QRectF
from PyQt6.QtGui import QPainter, QColor, QFont, QFontMetrics, QPainterPath
from PyQt6.QtWidgets import QApplication, QWidget

W, H = 420, 64                     # window size; the pill is drawn inside it
BARS, BAR_W, GAP = 11, 3, 3
IDLE = dict(w=40, h=8, bg=0.55, edge=0.22)
ACTIVE = dict(w=104, h=32, bg=0.92, edge=0.12)


class Pill(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(W, H)
        self.font_ = QFont(); self.font_.setPixelSize(12)
        self.state, self.text, self.msg_until = "idle", "", 0.0
        self.cur = dict(IDLE)
        self.level = 0.0                               # smoothed mic level
        self.bars = [0.0] * BARS
        self.jitter = [random.uniform(0.55, 1.0) for _ in range(BARS)]
        self.t = 0.0
        self.place()
        t = QTimer(self); t.timeout.connect(self.tick); t.start(16)

    def place(self):
        g = (QApplication.screenAt(self.cursor().pos()) or QApplication.primaryScreen()).availableGeometry()
        if os.environ.get("DICTD_OVERLAY_POS", "bottom") == "right":
            self.move(g.right() - W - 4, g.center().y() - H // 2)
        else:
            self.move(g.center().x() - W // 2, g.bottom() - H - 6)

    def command(self, line):
        cmd, _, arg = line.strip().partition(" ")
        if cmd == "lvl":
            try:
                v = float(arg)
                self.level = max(self.level * 0.5, 0.0 if v < 0.12 else min(1.0, v))   # room noise -> flat
            except ValueError: pass
            return
        if cmd in ("idle", "rec", "busy"):
            if cmd == "rec": self.place()                  # follow the screen the mouse is on
            self.state, self.level = cmd, 0.0
        elif cmd == "msg":
            self.state, self.text, self.msg_until = "msg", arg, time.time() + 3.5

    def target(self):
        if self.state == "idle": return IDLE
        if self.state == "msg":
            return dict(ACTIVE, w=QFontMetrics(self.font_).horizontalAdvance(self.text) + 32)
        return ACTIVE

    def tick(self):
        self.t += 0.016
        if self.state == "msg" and time.time() > self.msg_until: self.state = "idle"
        for k, v in self.target().items(): self.cur[k] += (v - self.cur[k]) * 0.22
        self.level *= 0.975                                 # decays between level updates (~10 per second)
        for i in range(BARS):                               # centre bars taller, each wobbles a bit
            shape = 1 - abs(i - (BARS - 1) / 2) / BARS
            goal = self.level * shape * (0.6 + 0.4 * math.sin(self.t * 9 + i * 1.7) * self.jitter[i]) \
                if self.state == "rec" else 0.0
            self.bars[i] += (goal - self.bars[i]) * 0.35
        self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.cur
        r = QRectF((W - c["w"]) / 2, H - c["h"] - 4, c["w"], c["h"])
        path = QPainterPath(); path.addRoundedRect(r, c["h"] / 2, c["h"] / 2)
        p.fillPath(path, QColor(14, 14, 16, int(255 * c["bg"])))
        p.setPen(QColor(255, 255, 255, int(255 * c["edge"]))); p.drawPath(path)
        grown = (c["h"] - IDLE["h"]) / (ACTIVE["h"] - IDLE["h"])  # 0 when idle, 1 when fully open
        if grown < 0.6: return
        a = int(255 * min(1, (grown - 0.6) / 0.4))
        cx, cy = r.center().x(), r.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        if self.state == "rec":
            x0 = cx - (BARS * BAR_W + (BARS - 1) * GAP) / 2
            for i, b in enumerate(self.bars):
                k = min(1.0, b * 1.5)
                bw = 2 + min(1.0, k * 4) * (BAR_W - 2)            # silent: tiny 2px dot; speaking: full bar
                h = bw + k * (c["h"] - 12)
                p.setBrush(QColor(255, 255, 255, int(a * (0.55 + 0.45 * min(1.0, k * 4)))))
                p.drawRoundedRect(QRectF(x0 + i * (BAR_W + GAP) + (BAR_W - bw) / 2, cy - h / 2, bw, h), bw / 2, bw / 2)
        elif self.state == "busy":                          # wave of dots: transcribing the last phrase
            for i in range(7):
                s = 0.5 + 0.5 * math.sin(self.t * 8 - i * 0.8)
                p.setBrush(QColor(255, 255, 255, int(a * (0.3 + 0.7 * s))))
                d = 3 + 1.5 * s
                p.drawEllipse(QRectF(cx - 27 + i * 9 - d / 2, cy - d / 2, d, d))
        elif self.state == "msg":
            p.setPen(QColor(255, 255, 255, a)); p.setFont(self.font_)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text)


def main():
    app = QApplication(sys.argv[:1])
    pill = Pill(); pill.show()
    if "--demo" in sys.argv:                                 # cycle through every state
        steps = [(0, "idle"), (1500, "rec")] + [(1500 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(40)] \
            + [(5600, "busy"), (7000, "idle"), (8500, "msg copied to clipboard: press ctrl+v"), (12500, "rec"),
               (13500, "idle")]
        for ms, cmd in steps: QTimer.singleShot(ms, lambda c=cmd: pill.command(c))
        QTimer.singleShot(15000, app.quit)
    else:
        buf = b""
        def read():
            nonlocal buf
            data = os.read(0, 4096)
            if not data: app.quit(); return                  # dictd went away
            buf += data
            *lines, buf = buf.split(b"\n")
            for l in lines: pill.command(l.decode(errors="replace"))
        sn = QSocketNotifier(0, QSocketNotifier.Type.Read); sn.activated.connect(read)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
