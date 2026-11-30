"""dictd overlay: a small floating pill that never takes keyboard focus.
  idle -> tiny dim lozenge     rec -> black pill, white bars following your voice
  busy -> pulsing dots         msg <text> -> short note, then back to idle
Default spot: right edge, vertically centred (the pill stands vertical there).
Drag it anywhere: near an edge it docks there (vertical on left/right) and grows out of that edge.
The spot is saved in ~/.config/dictd/overlay.json. Double-click the pill to put it back at the default.
dictd starts this and writes one command per line to its stdin: idle | rec | lvl <0..1> | busy | msg <text>.
Try it alone: uv run overlay.py --demo"""
import json, math, os, random, sys, time
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")   # Wayland apps can't place their own windows; XWayland can
from PyQt6.QtCore import Qt, QTimer, QSocketNotifier, QRectF, QPoint
from PyQt6.QtGui import QPainter, QColor, QFont, QFontMetrics, QPainterPath, QRegion
from PyQt6.QtWidgets import QApplication, QWidget

W, H = 440, 160                    # window size; the pill is drawn inside it, the rest is see- and click-through
BARS, BAR_W, GAP = 11, 3, 3
IDLE = dict(w=40, h=8, bg=0.55, edge=0.22, red=0.0)          # w = length along the pill, h = thickness
ACTIVE = dict(w=104, h=32, bg=0.92, edge=0.12, red=0.0)
NOPE = dict(w=46, h=11, bg=0.95, edge=0.35, red=1.0)   # heard nothing: brief red blip, then idle
EDGE_GAP, SNAP = 6, 90             # px from the screen edge when docked; how close counts as "at the edge"
CONF = os.path.expanduser("~/.config/dictd/overlay.json")


class Pill(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(W, H)
        self.font_ = QFont(); self.font_.setPixelSize(12)
        self.state, self.text, self.msg_until = "idle", "", 0.0
        self.cur = dict(IDLE)
        self.level = 0.0                               # smoothed mic level
        self.bars = [0.0] * BARS
        self.jitter = [random.uniform(0.55, 1.0) for _ in range(BARS)]
        self.t, self.drag, self.mask_ = 0.0, None, None
        self.anchor = self.load()                      # global position of the pill's centre
        self.place()
        t = QTimer(self); t.timeout.connect(self.tick); t.start(16)

    # ---- position -------------------------------------------------------------------------------------------
    def screen_geo(self):
        return (QApplication.screenAt(self.anchor) or QApplication.primaryScreen()).geometry()

    def default(self):
        g = QApplication.primaryScreen().geometry()
        return QPoint(g.right() - EDGE_GAP - ACTIVE["h"] // 2, g.center().y())

    def load(self):
        try:
            x, y = json.load(open(CONF))["pos"]
            if QApplication.screenAt(QPoint(x, y)):
                return QPoint(x, y)
        except Exception:
            pass
        return self.default()

    def save(self):
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        json.dump({"pos": [self.anchor.x(), self.anchor.y()]}, open(CONF, "w"))

    def side(self):
        """Screen edge the pill is docked to (left/right/top/bottom), or None when floating."""
        g, a = self.screen_geo(), self.anchor
        d = {"left": a.x() - g.left(), "right": g.right() - a.x(), "top": a.y() - g.top(), "bottom": g.bottom() - a.y()}
        k = min(d, key=d.get)
        return k if d[k] < SNAP else None

    def vertical(self):
        return self.side() in ("left", "right")

    def snap(self):
        """After a drag: dock to the nearest edge if close to it, else just keep it on screen."""
        g, x, y = self.screen_geo(), self.anchor.x(), self.anchor.y()
        side, t, l = self.side(), ACTIVE["h"] // 2 + EDGE_GAP, ACTIVE["w"] // 2 + EDGE_GAP
        clamp = lambda v, lo, hi: min(max(v, lo), hi)
        if side in ("left", "right"):
            x = g.left() + t if side == "left" else g.right() - t
            y = clamp(y, g.top() + l, g.bottom() - l)
        elif side in ("top", "bottom"):
            y = g.top() + t if side == "top" else g.bottom() - t
            x = clamp(x, g.left() + l, g.right() - l)
        else:
            x, y = clamp(x, g.left() + l, g.right() - l), clamp(y, g.top() + t, g.bottom() - t)
        self.anchor = QPoint(x, y)

    def place(self):
        g = self.screen_geo()
        x = min(max(self.anchor.x() - W // 2, g.left()), g.right() + 1 - W)
        y = min(max(self.anchor.y() - H // 2, g.top()), g.bottom() + 1 - H)
        self.move(x, y)

    def pill_rect(self):
        """Pill rectangle in window coordinates. Docked: its outer side stays on the screen edge and it grows
        inwards (pops out of the edge). Messages are always horizontal."""
        c, side = self.cur, self.side()
        vert = side in ("left", "right") and self.state != "msg"
        w, h = (c["h"], c["w"]) if vert else (c["w"], c["h"])
        g, ox, oy = self.screen_geo(), self.x(), self.y()
        x, y = self.anchor.x() - ox - w / 2, self.anchor.y() - oy - h / 2
        if side == "right": x = g.right() + 1 - EDGE_GAP - ox - w
        elif side == "left": x = g.left() + EDGE_GAP - ox
        elif side == "bottom": y = g.bottom() + 1 - EDGE_GAP - oy - h
        elif side == "top": y = g.top() + EDGE_GAP - oy
        x = min(max(x, 2), W - w - 2); y = min(max(y, 2), H - h - 2)
        return QRectF(x, y, w, h), vert

    # ---- mouse: drag to move, double-click to reset -----------------------------------------------------------
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.drag = ev.globalPosition().toPoint() - self.anchor

    def mouseMoveEvent(self, ev):
        if self.drag is not None:
            self.anchor = ev.globalPosition().toPoint() - self.drag; self.place()

    def mouseReleaseEvent(self, ev):
        if self.drag is not None:
            self.drag = None; self.snap(); self.place(); self.save()

    def mouseDoubleClickEvent(self, ev):
        self.anchor = self.default(); self.place(); self.save()

    # ---- state ------------------------------------------------------------------------------------------------
    def command(self, line):
        cmd, _, arg = line.strip().partition(" ")
        if cmd == "lvl":
            try:
                v = float(arg)
                self.level = max(self.level * 0.5, 0.0 if v < 0.12 else min(1.0, v))   # room noise -> flat
            except ValueError: pass
            return
        if cmd in ("idle", "rec", "busy"):
            self.state, self.level = cmd, 0.0
        elif cmd == "nope":
            self.state, self.msg_until = "nope", time.time() + 0.6
        elif cmd == "msg":
            self.state, self.text, self.msg_until = "msg", arg, time.time() + 3.5

    def target(self):
        if self.state == "idle": return IDLE
        if self.state == "nope": return NOPE
        if self.state == "msg":
            return dict(ACTIVE, w=QFontMetrics(self.font_).horizontalAdvance(self.text) + 32)
        return ACTIVE

    def tick(self):
        self.t += 0.016
        if self.state in ("msg", "nope") and time.time() > self.msg_until: self.state = "idle"
        for k, v in self.target().items(): self.cur[k] += (v - self.cur[k]) * 0.22
        self.level *= 0.975                                 # decays between level updates (~10 per second)
        for i in range(BARS):                               # centre bars taller, each wobbles a bit
            shape = 1 - abs(i - (BARS - 1) / 2) / BARS
            goal = self.level * shape * (0.6 + 0.4 * math.sin(self.t * 9 + i * 1.7) * self.jitter[i]) \
                if self.state == "rec" else 0.0
            self.bars[i] += (goal - self.bars[i]) * 0.35
        r = self.pill_rect()[0].adjusted(-6, -6, 6, 6).toAlignedRect()   # only the pill (+grab margin) takes clicks
        if r != self.mask_:
            self.mask_ = r; self.setMask(QRegion(r))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.cur
        r, vert = self.pill_rect()
        rad = min(r.width(), r.height()) / 2
        path = QPainterPath(); path.addRoundedRect(r, rad, rad)
        red = max(0.0, min(1.0, c["red"]))
        p.fillPath(path, QColor(int(14 + 210 * red), int(14 + 34 * red), int(16 + 36 * red), int(255 * c["bg"])))
        p.setPen(QColor(255, int(255 - 155 * red), int(255 - 155 * red), int(255 * c["edge"]))); p.drawPath(path)
        grown = (c["h"] - IDLE["h"]) / (ACTIVE["h"] - IDLE["h"])  # 0 when idle, 1 when fully open
        if grown < 0.6: return
        a = int(255 * min(1, (grown - 0.6) / 0.4))
        p.translate(r.center())
        if vert: p.rotate(90)                               # draw as if horizontal, turned on its side
        p.setPen(Qt.PenStyle.NoPen)
        if self.state == "rec":
            x0 = -(BARS * BAR_W + (BARS - 1) * GAP) / 2
            for i, b in enumerate(self.bars):
                k = min(1.0, b * 1.5)
                bw = 2 + min(1.0, k * 4) * (BAR_W - 2)            # silent: tiny 2px dot; speaking: full bar
                h = bw + k * (c["h"] - 12)
                p.setBrush(QColor(255, 255, 255, int(a * (0.55 + 0.45 * min(1.0, k * 4)))))
                p.drawRoundedRect(QRectF(x0 + i * (BAR_W + GAP) + (BAR_W - bw) / 2, -h / 2, bw, h), bw / 2, bw / 2)
        elif self.state == "busy":                          # wave of dots: transcribing the last phrase
            for i in range(7):
                s = 0.5 + 0.5 * math.sin(self.t * 8 - i * 0.8)
                p.setBrush(QColor(255, 255, 255, int(a * (0.3 + 0.7 * s))))
                d = 3 + 1.5 * s
                p.drawEllipse(QRectF(-27 + i * 9 - d / 2, -d / 2, d, d))
        elif self.state == "msg":
            p.setPen(QColor(255, 255, 255, a)); p.setFont(self.font_)
            p.drawText(QRectF(-r.width() / 2, -r.height() / 2, r.width(), r.height()), Qt.AlignmentFlag.AlignCenter,
                       self.text)


def main():
    app = QApplication(sys.argv[:1])
    pill = Pill(); pill.show()
    if "--demo" in sys.argv:                                 # cycle through every state
        steps = [(0, "idle"), (1500, "rec")] + [(1500 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(40)] \
            + [(5600, "busy"), (7000, "idle"), (8000, "nope"), (9500, "msg copied to clipboard: press ctrl+v"), (12500, "rec"),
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
