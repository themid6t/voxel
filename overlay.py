"""dictd overlay: a small floating pill that never takes keyboard focus.
  idle -> tiny dim lozenge     rec -> black pill, white bars following your voice
  busy -> pulsing dots         msg <text> -> short note, then back to idle
  rec/lock -> also a tiny red dot (steady; slowly pulsing when hands-free)      paused -> amber lozenge until another state
  nope -> brief red blip       settings <json> -> {"paused","fillers","numbers","has_last"} for the menu
Default spot: right edge, vertically centred (the pill stands vertical there).
Drag it anywhere: near an edge it docks there (vertical on left/right) and grows out of that edge.
The spot is saved in ~/.config/dictd/overlay.json. Double-click the pill to put it back at the default.
Right-click it for a menu. Idle/paused pill hides while the active window is full-screen.
dictd starts this and writes one command per line to its stdin:
  idle | rec | lock | lvl <0..1> | busy | msg <text> | nope | paused | settings <json>
and reads one command per line from its stdout (menu actions; nothing else is printed there):
  pause | resume | fillers keep | fillers drop | numbers on | numbers off | media on | media off | repaste
Try it alone: uv run overlay.py --demo"""
import json, math, os, random, shutil, subprocess, sys, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")   # Wayland apps can't place their own windows; XWayland can
from PyQt6.QtCore import Qt, QTimer, QSocketNotifier, QRectF, QPoint
from PyQt6.QtGui import QPainter, QColor, QFont, QFontMetrics, QPainterPath, QRegion
from PyQt6.QtWidgets import QApplication, QWidget, QMenu
from PyQt6.QtGui import QActionGroup
import styles

W, H = 440, 160                    # window size; the pill is drawn inside it, the rest is see- and click-through
BARS = 11
MSG_T = 32                         # thickness of the text note (all styles)
EDGE_GAP, SNAP = 6, 90             # px from the screen edge when docked; how close counts as "at the edge"
CONF = os.path.expanduser("~/.config/dictd/overlay.json")
WORDS = os.path.expanduser("~/.config/dictd/words.txt")
HISTORY = os.path.expanduser("~/.local/share/dictd/history.log")
MENU_CSS = """QMenu { background: rgba(14,14,16,240); color: white; border: 1px solid rgba(255,255,255,40);
  border-radius: 10px; padding: 6px; font-size: 12px; }
QMenu::item { padding: 5px 16px 5px 8px; border-radius: 6px; }
QMenu::item:selected { background: rgba(255,255,255,30); }
QMenu::item:disabled { color: rgba(255,255,255,90); }
QMenu::separator { height: 1px; background: rgba(255,255,255,40); margin: 4px 8px; }"""


def out(cmd):
    """Reverse channel to dictd: one command per line on stdout."""
    print(cmd, flush=True)


def fullscreen_active():
    """Is the active window full-screen? kdotool finds it, KWin's getWindowInfo says. Any failure = no."""
    kd = shutil.which("kdotool") or os.path.expanduser("~/.local/bin/kdotool")
    try:
        wid = subprocess.run([kd, "getactivewindow"], capture_output=True, text=True, timeout=3).stdout.strip()
        info = subprocess.run(["gdbus", "call", "--session", "--dest", "org.kde.KWin", "--object-path", "/KWin",
                               "--method", "org.kde.KWin.getWindowInfo", wid],
                              capture_output=True, text=True, timeout=3).stdout
        return bool(wid) and "'fullscreen': <true>" in info
    except Exception:
        return False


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
        self.style = self.load_style()
        self.cur = dict(w=self.size("idle")[0], h=self.size("idle")[1], red=0.0, amb=0.0)   # w: length, h: thickness
        self.peaks, self.hist, self.st, self.clock, self.preview_until = [0.0] * BARS, [0.0] * 48, {}, 0.0, 0.0
        self.level = 0.0                               # smoothed mic level
        self.bars = [0.0] * BARS
        self.jitter = [random.uniform(0.55, 1.0) for _ in range(BARS)]
        self.t, self.drag, self.mask_ = 0.0, None, None
        self._shown = None
        self.settings = dict(paused=False, fillers=False, numbers=True, media=True, has_last=False)
        self.menu, self.fs = None, False               # fs: written by the poll thread, read by tick
        self.menu_timer = QTimer(self, singleShot=True, interval=8000)   # menu may miss outside clicks (XWayland)
        self.menu_timer.timeout.connect(self.close_menu)
        threading.Thread(target=self.poll_fullscreen, daemon=True).start()
        self.anchor = self.load()                      # global position of the pill's centre
        self.place()
        t = QTimer(self); t.timeout.connect(self.tick); t.start(16)

    # ---- style ----------------------------------------------------------------------------------------------
    def size(self, which):
        _, idle, active, _ = styles.STYLES[self.style]
        return idle if which == "idle" else active

    def load_style(self):
        try:
            name = json.load(open(CONF)).get("style")
            if name in styles.STYLES: return name
        except Exception:
            pass
        return styles.DEFAULT

    def set_style(self, name):
        self.style, self.st = name, {}
        self.save(); self.preview_until = time.time() + 2.5          # show it off for a moment

    # ---- position -------------------------------------------------------------------------------------------
    def screen_geo(self):
        return (QApplication.screenAt(self.anchor) or QApplication.primaryScreen()).geometry()

    def default(self):
        g = QApplication.primaryScreen().geometry()
        return QPoint(g.right() - EDGE_GAP - 16, g.center().y())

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
        json.dump({"pos": [self.anchor.x(), self.anchor.y()], "style": self.style}, open(CONF, "w"))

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
        side, t, l = self.side(), 16 + EDGE_GAP, 66 + EDGE_GAP     # room for the largest style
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
        elif ev.button() == Qt.MouseButton.RightButton:
            self.open_menu(ev.globalPosition().toPoint())

    def mouseMoveEvent(self, ev):
        if self.drag is not None:
            self.anchor = ev.globalPosition().toPoint() - self.drag; self.place()

    def mouseReleaseEvent(self, ev):
        if self.drag is not None:
            self.drag = None; self.snap(); self.place(); self.save()

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton: self.reset()

    def reset(self):
        self.anchor = self.default(); self.place(); self.save()

    # ---- right-click menu ---------------------------------------------------------------------------------------
    def open_menu(self, pos):
        self.close_menu()
        s, m = self.settings, QMenu()
        m.setWindowFlags(m.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        m.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground); m.setStyleSheet(MENU_CSS)
        def toggle(label, key, on, off):
            a = m.addAction(label); a.setCheckable(True); a.setChecked(bool(s[key]))
            a.toggled.connect(lambda v: (s.__setitem__(key, v), out(on if v else off)))   # optimistic
        toggle("Pause dictation", "paused", "pause", "resume")
        toggle("Keep filler words (uh, um)", "fillers", "fillers keep", "fillers drop")
        toggle("Format times (4:30)", "numbers", "numbers on", "numbers off")
        toggle("Pause music while dictating", "media", "media on", "media off")
        m.addAction("Paste last dictation", lambda: out("repaste")).setEnabled(bool(s["has_last"]))
        sm = m.addMenu("Style"); sm.setStyleSheet(MENU_CSS)
        sm.setWindowFlags(sm.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        sm.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        grp, last_group = QActionGroup(sm), None
        for name, (group, *_rest) in styles.STYLES.items():
            if group != last_group:
                if last_group: sm.addSeparator()
                sm.addSection(group); last_group = group
            a = sm.addAction(name); a.setCheckable(True); a.setChecked(name == self.style); grp.addAction(a)
            a.triggered.connect(lambda _, n=name: self.set_style(n))
        sm.hovered.connect(lambda _: self.menu_timer.start())
        m.addSeparator()
        m.addAction("Edit word list…", self.edit_words)
        m.addAction("Open history", lambda: self.xdg_open(HISTORY))
        m.addAction("Reset position", self.reset)
        m.hovered.connect(lambda _: self.menu_timer.start())          # any interaction restarts the 8 s
        m.aboutToHide.connect(self.menu_timer.stop)
        self.menu = m; m.popup(pos); self.menu_timer.start()

    def close_menu(self):
        if self.menu: self.menu.close(); self.menu.deleteLater(); self.menu = None

    def edit_words(self):
        if not os.path.exists(WORDS):
            os.makedirs(os.path.dirname(WORDS), exist_ok=True)
            open(WORDS, "w").write('# one word or "wrong => right" per line\n')
        self.xdg_open(WORDS)

    @staticmethod
    def xdg_open(path):    # never inherit our stdout: that is the channel to dictd
        subprocess.Popen(["xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True,
                         env={k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"})  # editor: native Wayland

    def poll_fullscreen(self):
        while True:
            self.fs = fullscreen_active(); time.sleep(1.5)

    # ---- state ------------------------------------------------------------------------------------------------
    def command(self, line):
        cmd, _, arg = line.strip().partition(" ")
        if cmd == "lvl":
            try:
                v = float(arg)
                self.level = max(self.level * 0.5, 0.0 if v < 0.12 else min(1.0, v))   # room noise -> flat
            except ValueError: pass
            return
        if cmd == "settings":
            try:
                v = json.loads(arg)
                if isinstance(v, dict): self.settings.update(v)
            except ValueError: pass
            return
        if cmd in ("rec", "lock"): self.close_menu()
        if cmd in ("idle", "rec", "lock", "busy", "paused"):
            if cmd in ("rec", "lock") and self.state not in ("rec", "lock"): self.clock = self.t * 1000
            self.state, self.level, self.preview_until = cmd, 0.0, 0.0
        elif cmd == "nope":
            self.state, self.msg_until = "nope", time.time() + 0.6
        elif cmd == "msg":
            self.state, self.text, self.msg_until = "msg", arg, time.time() + 3.5

    def shown_state(self):
        """The state being drawn: a style preview plays 'recording' for a moment while idle."""
        return "rec" if self.state == "idle" and time.time() < self.preview_until else self.state

    def target(self):
        (il, it), (al, at) = self.size("idle"), self.size("active")
        s = self.shown_state()
        if s == "idle": return dict(w=il, h=it, red=0.0, amb=0.0)
        if s == "paused": return dict(w=il * 1.1, h=it * 1.25, red=0.0, amb=1.0)
        if s == "nope": return dict(w=il * 1.2, h=it * 1.35, red=1.0, amb=0.0)
        if s == "msg": return dict(w=QFontMetrics(self.font_).horizontalAdvance(self.text) + 32, h=MSG_T, red=0.0, amb=0.0)
        return dict(w=al, h=at, red=0.0, amb=0.0)

    def tick(self):
        self.t += 0.016
        if self.state in ("msg", "nope") and time.time() > self.msg_until: self.state = "idle"
        hide = self.fs and self.state in ("idle", "paused")       # out of the way of full-screen video/games
        if hide == self.isVisible(): self.setVisible(not hide)
        moving = self.shown_state() not in ("idle", "paused") or self.drag is not None
        if self.preview_until and time.time() < self.preview_until:   # fake voice for the style preview
            self.level = max(self.level, 0.35 + 0.5 * abs(math.sin(self.t * 7) * math.sin(self.t * 2.3)))
        for k, v in self.target().items():
            d = v - self.cur[k]
            if abs(d) > 0.002: moving = True
            self.cur[k] += d * 0.22
        self.level *= 0.975                                 # decays between level updates (~10 per second)
        for i in range(BARS):                               # centre bars taller, each wobbles a bit
            shape = 1 - abs(i - (BARS - 1) / 2) / BARS
            goal = self.level * shape * (0.6 + 0.4 * math.sin(self.t * 9 + i * 1.7) * self.jitter[i]) \
                if self.shown_state() in ("rec", "lock") else 0.0
            self.bars[i] += (goal - self.bars[i]) * 0.35
            self.peaks[i] = max(self.bars[i], self.peaks[i] - 0.012)
        self.hist = self.hist[1:] + [self.level if self.shown_state() in ("rec", "lock") else 0.0]
        r = self.pill_rect()[0].adjusted(-16, -16, 16, 16).toAlignedRect()   # pill + glow/grab margin; rest clicks through
        if r != self.mask_:
            self.mask_ = r; self.setMask(QRegion(r)); moving = True
        if moving or self.isVisible() != self._shown:          # settled idle pill: no repaints (saves CPU)
            self._shown = self.isVisible(); self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.setPen(Qt.PenStyle.NoPen)
        c, (r, vert) = self.cur, self.pill_rect()
        if self.state == "msg":                              # notes look the same in every style
            rad = min(r.width(), r.height()) / 2; path = QPainterPath(); path.addRoundedRect(r, rad, rad)
            p.fillPath(path, QColor(14, 14, 16, 235)); p.setPen(QColor(255, 255, 255, 30)); p.drawPath(path)
            p.setPen(QColor(255, 255, 255, 235)); p.setFont(self.font_); p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text)
            return
        (il, it), (al, at) = self.size("idle"), self.size("active")
        f = styles.Frame()
        f.r, f.vert, f.side, f.state, f.t = r, vert, self.side(), self.shown_state(), self.t * 1000
        f.grown = max(0.0, min(1.0, (c["h"] - it) / ((at - it) or 1)))
        f.a = max(0.0, min(1.0, (f.grown - 0.6) / 0.4))
        f.lv, f.L, f.T = min(1.0, self.level), c["w"], c["h"]
        f.red, f.amb = max(0.0, min(1.0, c["red"])), max(0.0, min(1.0, c["amb"]))
        f.bars, f.peaks, f.hist, f.st, f.edge_gap, f.clock = self.bars, self.peaks, self.hist, self.st, EDGE_GAP, self.clock
        styles.STYLES[self.style][3](p, f)


def main():
    app = QApplication(sys.argv[:1])
    pill = Pill(); pill.show()
    if "--demo" in sys.argv:                                 # cycle through every state
        steps = [(0, "idle"), (1500, "rec")] + [(1500 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(40)] \
            + [(5600, "busy"), (7000, "idle"), (8000, "nope"), (9500, "msg copied to clipboard: press ctrl+v"), (12500, "rec"),
               (13500, "lock")] + [(13600 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(30)] \
            + [(16800, "idle"), (17500, "paused"), (20000, "idle")]
        if len(sys.argv) > 2: pill.style = sys.argv[2]                 # uv run overlay.py --demo "Ember Dot"
        for ms, cmd in steps: QTimer.singleShot(ms, lambda c=cmd: pill.command(c))
        QTimer.singleShot(21500, app.quit)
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
