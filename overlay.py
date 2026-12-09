"""voxel overlay: a small floating pill that never takes keyboard focus.
  idle -> tiny dim lozenge     rec -> black pill, white bars following your voice
  busy -> pulsing dots         msg <text> -> short note, then back to idle
  rec/lock -> also a tiny red dot (steady; slowly pulsing when hands-free)      paused -> amber lozenge until another state
  nope -> brief red blip       settings <json> -> {"paused","fillers","numbers","media","sounds","enter","has_last",
                                                   "keys": {"hold","hold2","repaste","cancel"}}
  last <text> -> the last dictation, shown in a note when you hover the pill for a moment (double-click it to fix it)
  partial <text> -> live transcript so far, shown in a small bubble beside the pill while recording/transcribing
                    (empty = hide); it lingers 1.2 s after the paste. Menu "Show live text" (overlay.json key live).
  stats <json> -> {"words_today","words_week","words_all","dictations_today","minutes_saved_today"}: menu header
Default spot: right edge, vertically centred (the pill stands vertical there).
Drag it anywhere: near an edge it docks there (vertical on left/right) and grows out of that edge. Docked, it also
snaps to the edge's 1/8, 1/4 ... 7/8 points when dropped within 40 px of one (ticks show them while dragging).
The spot is saved in ~/.config/voxel/overlay.json. Double-click the pill to put it back at the default.
Right-click it for a menu; scroll on it to flip through the styles. Idle/paused pill hides while the active
window is full-screen. Menu "Size", "Accent", "Idle visibility" (opacity after 4 s idle: Full 100%, Soft 60%,
Faint 35%, Ghost 15%) and "Hide when idle" are kept in overlay.json too (keys size, accent, idle_opacity, hide; an
old "fade": true means Soft, false Full). A hidden pill comes back while the mouse touches the screen edge
where it is docked (a 4 px strip); a floating one, while over its spot. Fallback: set "hide": false in overlay.json.
voxel starts this and writes one command per line to its stdin:
  idle | rec | lock | lvl <0..1> | busy | msg <text> | nope | paused | last <text> | partial <text> | stats <json>
  | settings <json>   (settings also has "commands", "history_days")
and reads one command per line from its stdout (menu actions; nothing else is printed there):
  pause | resume | fillers keep | fillers drop | numbers on | numbers off | media on | media off
  | sounds on | sounds off | enter on | enter off | repaste
  | capture hold | capture hold2 | capture repaste | capture cancel | clear hold2   (voxel then asks for the keys in a msg)
  | history <days, 0 = forever> | clear history | voicefilter on | voicefilter off | repaste unfiltered | commands on | commands off
  | stats (asks for a fresh stats line; sent when the menu opens) | open stats
  | fix {"old": <text>, "new": <text>}   (single-line JSON, from "Fix last dictation…")
Try it alone: uv run overlay.py --demo"""
import json, math, os, random, shutil, subprocess, sys, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")   # Wayland apps can't place their own windows; XWayland can
from PyQt6.QtCore import Qt, QTimer, QSocketNotifier, QRectF, QPointF, QPoint, QRect, QSize
from PyQt6.QtGui import (QPainter, QColor, QFont, QFontMetrics, QPainterPath, QRegion, QTextLayout, QTextOption,
                         QKeySequence, QShortcut, QCursor)
from PyQt6.QtWidgets import (QApplication, QWidget, QMenu, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
                             QHBoxLayout)
from PyQt6.QtGui import QActionGroup
import styles

W, H = 440, 200                    # window size; the pill is drawn inside it, the rest is see- and click-through
BARS = 11
MSG_T = 32                         # thickness of the text note (all styles)
EDGE_GAP, SNAP = 6, 90             # px from the screen edge when docked; how close counts as "at the edge"
KEYS = dict(hold="ctrl+meta", hold2="", repaste="v", cancel="esc")   # voxel's defaults, until its settings line says otherwise
SIZES = {"Small": 0.75, "Medium": 1.0, "Large": 1.25}
IDLE_VIS = {"Full": 1.0, "Soft": 0.6, "Faint": 0.35, "Ghost": 0.15}   # pill opacity after 4 s idle
SNAP_PT = 40                       # docked: snap along the edge to its 1/8 .. 7/8 points when this close
STRIP = 4                          # hidden pill: px along the docked screen edge that bring it back on hover
FLAGS = (Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.X11BypassWindowManagerHint)
CONF = os.path.expanduser("~/.config/voxel/overlay.json")
WORDS = os.path.expanduser("~/.config/voxel/words.txt")
HISTORY = os.path.expanduser("~/.local/share/voxel/history.log")
MENU_CSS = """QMenu { background: rgba(14,14,16,240); color: white; border: 1px solid rgba(255,255,255,40);
  border-radius: 10px; padding: 6px; font-size: 12px; }
QMenu::item { padding: 5px 16px 5px 8px; border-radius: 6px; }
QMenu::item:selected { background: rgba(255,255,255,30); }
QMenu::item:disabled { color: rgba(255,255,255,90); }
QMenu::separator { height: 1px; background: rgba(255,255,255,40); margin: 4px 8px; }"""
NOTE_CSS = "QLabel { color: rgba(255,255,255,235); padding: 8px 11px; }"
FIX_CSS = """QPlainTextEdit { background: rgba(255,255,255,14); color: white; border: 1px solid rgba(255,255,255,40);
  border-radius: 6px; padding: 4px; font-size: 13px; selection-background-color: rgba(255,255,255,70); }
QPushButton { background: rgba(255,255,255,22); color: white; border: none; border-radius: 6px; padding: 5px 14px;
  font-size: 12px; }
QPushButton:hover { background: rgba(255,255,255,40); }
QPushButton:default { background: rgba(255,255,255,60); }"""
LIVE_W, LIVE_LINES, LIVE_CHARS, LIVE_LINGER, FRESH = 320, 2, 140, 1.2, 0.25   # bubble; FRESH: word fade-in, s


def out(cmd):
    """Reverse channel to voxel: one command per line on stdout."""
    print(cmd, flush=True)


class StayMenu(QMenu):
    """Ticking a checkbox or picking a style/size/accent keeps the menu open; plain actions close it as usual."""
    def mouseReleaseEvent(self, ev):
        a = self.actionAt(ev.position().toPoint())
        if a and a.isCheckable() and a.isEnabled() and not a.menu():
            a.trigger(); self.hovered.emit(a); return
        super().mouseReleaseEvent(ev)


class Shield(QWidget):
    """Invisible full-screen layer under the open menu: a click anywhere else closes the menu. (On Wayland an X11
    popup never hears clicks that land on other apps' windows, so without this the menu would stay up.)"""
    def __init__(self, on_click):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.X11BypassWindowManagerHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground); self.on_click = on_click

    def paintEvent(self, _):
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, 1))       # alpha 1: invisible, but still takes clicks

    def mousePressEvent(self, _): self.on_click()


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


def wrap(text, font, width=254, lines=4):
    """Word-wrap text to at most `lines` lines of `width` px; the last one ends in "…" if text is left over."""
    lay, fm, out = QTextLayout(text, font), QFontMetrics(font), []
    opt = QTextOption(); opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere); lay.setTextOption(opt)
    lay.beginLayout()
    while len(out) < lines and (l := lay.createLine()).isValid():
        l.setLineWidth(width); a = l.textStart()
        out.append(fm.elidedText(text[a:], Qt.TextElideMode.ElideRight, width) if len(out) == lines - 1
                   else text[a:a + l.textLength()].rstrip())
    lay.endLayout()
    return "\n".join(out)


def tail(text, font, width=LIVE_W, lines=LIVE_LINES, chars=LIVE_CHARS):
    """The end of text that fits `lines` lines of `width` px (and ~`chars` chars), starting at a word, "…" if cut."""
    words = text.split(" "); cut = False
    while len(words) > 1 and (len(" ".join(words)) > chars
                              or wrap(("… " if cut else "") + " ".join(words), font, width, 99).count("\n") >= lines):
        words.pop(0); cut = True
    s = ("… " if cut else "") + " ".join(words)
    return [l.rstrip() for l in wrap(s, font, width, lines).split("\n")]


def beside(w, pr, side, g, gap):
    """Move window w next to pill rect pr (global): on the inner side, away from the docked edge; above (or below
    when there is no room) when floating."""
    ww, h, c = w.width(), w.height(), pr.center()
    x, y = c.x() - ww / 2, c.y() - h / 2
    if side == "right": x = pr.left() - gap - ww
    elif side == "left": x = pr.right() + gap
    elif side == "top" or (side is None and pr.top() - gap - h < g.top()): y = pr.bottom() + gap
    else: y = pr.top() - gap - h
    w.move(int(min(max(x, g.left()), g.right() + 1 - ww)), int(min(max(y, g.top()), g.bottom() + 1 - h)))


def bubble_bg(w, op=1.0):
    p = QPainter(w); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.setOpacity(op)
    p.setPen(QColor(255, 255, 255, 30)); p.setBrush(QColor(14, 14, 16, 235))
    p.drawRoundedRect(QRectF(w.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
    return p


class Note(QLabel):
    """Last dictation, shown next to the pill on hover. Its own little window: never focused. Double-click: fix it."""
    def __init__(self, on_double=None):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setTextFormat(Qt.TextFormat.PlainText); self.setStyleSheet(NOTE_CSS)
        font = QFont(); font.setPixelSize(12); self.setFont(font)
        self.on_double = on_double

    def paintEvent(self, ev):
        bubble_bg(self).end()
        super().paintEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        if self.on_double and ev.button() == Qt.MouseButton.LeftButton: self.hide(); self.on_double()

    def show_at(self, text, pr, side, g, gap):
        """pr: pill rect (global). Sits on the pill's inner side, away from the docked edge (above when floating)."""
        self.setText(wrap(text, self.font())); self.adjustSize()
        beside(self, pr, side, g, gap); self.show()


class Live(QWidget):
    """Live transcript bubble beside the pill while dictating: the tail of the text, new words fading in.
    Like Note but never takes the mouse either (clicks go to the app underneath)."""
    PAD_X, PAD_Y = 10, 6

    def __init__(self):
        super().__init__(None, FLAGS | Qt.WindowType.WindowTransparentForInput)
        for a in (Qt.WidgetAttribute.WA_TranslucentBackground, Qt.WidgetAttribute.WA_ShowWithoutActivating,
                  Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            self.setAttribute(a)
        self.font_ = QFont(); self.font_.setPixelSize(12)
        self.text, self.lines, self.fresh, self.fresh_t, self.op, self.painted_k = "", [], 0, 0.0, 0.0, 1.0

    def set_text(self, text):
        """New partial: the words past the part both texts share fade in."""
        old, new = self.text.split(), text.split()
        same = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
        if len(new) > same: self.fresh, self.fresh_t, self.painted_k = len(new) - same, time.time(), 0.0
        self.text, self.lines = text, tail(text, self.font_)
        fm = QFontMetrics(self.font_)
        self.resize(max(fm.horizontalAdvance(l) for l in self.lines) + 2 * self.PAD_X + 1,
                    len(self.lines) * fm.lineSpacing() + 2 * self.PAD_Y)
        self.update()

    def paintEvent(self, _):
        p = bubble_bg(self, self.op); p.setFont(self.font_); fm = QFontMetrics(self.font_)
        k = self.painted_k = min(1.0, (time.time() - self.fresh_t) / FRESH)   # 0 -> 1 while the newest words come in
        words = [l.split(" ") for l in self.lines]; left = sum(map(len, words))   # words not yet drawn
        y = self.PAD_Y + fm.ascent()
        for line in words:
            x = self.PAD_X
            for wd in line:
                new = left <= self.fresh; left -= 1
                p.setPen(QColor(255, 255, 255, int(230 * (k if new else 1.0))))
                p.drawText(QPointF(x, y + (3 * (1 - k) if new else 0)), wd)
                x += fm.horizontalAdvance(wd + " ")
            y += fm.lineSpacing()
        p.end()


class Fixer(QWidget):
    """Small editor for the last dictation. Unlike everything else here it takes keyboard focus (a real window)."""
    def __init__(self, text, on_save):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)   # closing it must not end the overlay
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Fix last dictation"); self.setStyleSheet(FIX_CSS)
        self.old, self.on_save = text, on_save
        self.ed = QPlainTextEdit(text); self.ed.selectAll()
        cancel, save = QPushButton("Cancel"), QPushButton("Save"); save.setDefault(True)
        cancel.clicked.connect(self.close); save.clicked.connect(self.save)
        row = QHBoxLayout(); row.addStretch(); row.addWidget(cancel); row.addWidget(save)
        lay = QVBoxLayout(self); lay.setContentsMargins(10, 10, 10, 10); lay.addWidget(self.ed); lay.addLayout(row)
        for keys, fn in (("Ctrl+Return", self.save), ("Ctrl+Enter", self.save), ("Esc", self.close)):
            QShortcut(QKeySequence(keys), self, fn)
    def sizeHint(self): return QSize(340, 160)                         # also what menu_pos() places by

    def paintEvent(self, _): bubble_bg(self).end()

    def showEvent(self, ev):
        super().showEvent(ev); self.raise_(); self.activateWindow(); self.ed.setFocus()

    def save(self):
        new = self.ed.toPlainText()
        if new.strip() and new != self.old: self.on_save(self.old, new)
        self.close()


class Ticks(QWidget):
    """While dragging near an edge: a faint tick at each snap point along it, the one it will land on bright."""
    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.side, self.pts, self.hot = None, [], None

    def show_for(self, g, side, pts, hot):
        if (side, pts, hot) == (self.side, self.pts, self.hot) and self.isVisible(): return
        self.side, self.pts, self.hot = side, pts, hot
        T = 14
        self.setGeometry({"left": QRect(g.left(), g.top(), T, g.height()), "right": QRect(g.right() + 1 - T, g.top(), T, g.height()),
                          "top": QRect(g.left(), g.top(), g.width(), T), "bottom": QRect(g.left(), g.bottom() + 1 - T, g.width(), T)}[side])
        self.show(); self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        vert, o = self.side in ("left", "right"), self.mapToGlobal(QPoint(0, 0))
        for v in self.pts:
            on = v == self.hot; n = 14 if on else 8; a = v - (o.y() if vert else o.x())
            far = self.width() - n if self.side == "right" else self.height() - n if self.side == "bottom" else 0
            r = QRectF(far, a - 1.5, n, 3) if vert else QRectF(a - 1.5, far, 3, n)
            p.setPen(QColor(0, 0, 0, 90 if on else 40)); p.setBrush(QColor(255, 255, 255, 235 if on else 90))
            p.drawRoundedRect(r, 1.5, 1.5)


class Pill(QWidget):
    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(W, H)
        self.font_ = QFont(); self.font_.setPixelSize(12)
        self.state, self.text, self.msg_until = "idle", "", 0.0
        try: conf = json.load(open(CONF))
        except Exception: conf = {}
        pick = lambda key, opts, dflt: conf.get(key) if conf.get(key) in opts else dflt
        self.style = pick("style", styles.STYLES, styles.DEFAULT)
        self.size_name, self.accent = pick("size", SIZES, "Medium"), pick("accent", styles.ACCENTS, "Red")
        self.idle_opacity = conf.get("idle_opacity") if conf.get("idle_opacity") in IDLE_VIS.values() \
            else 1.0 if conf.get("fade") is False else IDLE_VIS["Soft"]
        self.hide = bool(conf.get("hide", False))
        self.live = bool(conf.get("live", True))       # "Show live text"
        self.bubble, self.partial, self.live_t = Live(), "", 0.0   # live_t: last time we were recording/busy
        self.stats, self.stats_act, self.fixer, self.note_grace = None, None, None, 0.0
        self.ticks = Ticks()
        self.last, self.note, self.hover, self.hover_t, self.idle_t, self.wheel = "", Note(self.open_fixer), False, 0.0, 0.0, 0
        self.op = 1.0                                  # pill opacity: 1, idle_opacity when faded, 0 when hidden
        self.cur = dict(w=self.size("idle")[0], h=self.size("idle")[1], red=0.0, amb=0.0)   # w: length, h: thickness
        self.peaks, self.hist, self.st, self.clock, self.preview_until = [0.0] * BARS, [0.0] * 48, {}, 0.0, 0.0
        self.level = 0.0                               # smoothed mic level
        self.bars = [0.0] * BARS
        self.jitter = [random.uniform(0.55, 1.0) for _ in range(BARS)]
        self.t, self.drag, self.mask_ = 0.0, None, None
        self._shown = None
        self.settings = dict(paused=False, fillers=False, numbers=True, media=True, sounds=False, enter=False,
                             commands=True, has_last=False, keys=KEYS)
        self.menu, self.fs = None, False               # fs: written by the poll thread, read by tick
        self.shield = Shield(lambda: self.close_menu())
        self.menu_timer = QTimer(self, singleShot=True, interval=8000)   # menu may miss outside clicks (XWayland)
        self.menu_timer.timeout.connect(self.close_menu)
        threading.Thread(target=self.poll_fullscreen, daemon=True).start()
        self.anchor = self.load(conf)                  # global position of the pill's centre
        self.place()
        t = QTimer(self); t.timeout.connect(self.tick); t.start(16)

    # ---- style ----------------------------------------------------------------------------------------------
    @property
    def k(self): return SIZES[self.size_name]

    def size(self, which):
        """(length, thickness) in screen px at the chosen size."""
        _, idle, active, _ = styles.STYLES[self.style]
        return tuple(v * self.k for v in (idle if which == "idle" else active))

    def set_style(self, name):
        self.st = {}; self.set_pref("style", name)

    def set_pref(self, key, value):
        setattr(self, key, value); self.snap(); self.place(); self.save()
        self.preview_until = time.time() + 2.5                         # show it off for a moment

    # ---- position -------------------------------------------------------------------------------------------
    def screen_geo(self):
        return (QApplication.screenAt(self.anchor) or QApplication.primaryScreen()).geometry()

    def default(self):
        g = QApplication.primaryScreen().geometry()
        return QPoint(g.right() - EDGE_GAP - 16, g.center().y())

    def load(self, conf):
        try:
            x, y = conf["pos"]
            if QApplication.screenAt(QPoint(x, y)):
                return QPoint(x, y)
        except Exception:
            pass
        return self.default()

    def save(self):
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        json.dump({"pos": [self.anchor.x(), self.anchor.y()], "style": self.style, "size": self.size_name,
                   "accent": self.accent, "idle_opacity": self.idle_opacity, "hide": self.hide, "live": self.live}, open(CONF, "w"))

    def side(self):
        """Screen edge the pill is docked to (left/right/top/bottom), or None when floating."""
        g, a = self.screen_geo(), self.anchor
        d = {"left": a.x() - g.left(), "right": g.right() - a.x(), "top": a.y() - g.top(), "bottom": g.bottom() - a.y()}
        k = min(d, key=d.get)
        return k if d[k] < SNAP else None

    def vertical(self):
        return self.side() in ("left", "right")

    def snap_points(self):
        """(side, the edge's 1/8..7/8 points along it, the one within SNAP_PT of the pill or None); side None: floating."""
        g, side = self.screen_geo(), self.side()
        if not side: return None, [], None
        lo, n, v = (g.top(), g.height(), self.anchor.y()) if side in ("left", "right") else (g.left(), g.width(), self.anchor.x())
        pts = [int(lo + (n - 1) * i / 8) for i in range(1, 8)]       # centre = g.center(), where reset puts it
        best = min(pts, key=lambda q: abs(q - v))
        return side, pts, best if abs(best - v) <= SNAP_PT else None

    def snap(self, points=False):
        """Dock to the nearest edge if close to it (after a drag also to a snap point), else just keep it on screen."""
        g, x, y = self.screen_geo(), self.anchor.x(), self.anchor.y()
        side, t, l = self.side(), 16 + EDGE_GAP, 66 * self.k + EDGE_GAP     # room for the largest style
        clamp = lambda v, lo, hi: min(max(v, lo), hi)
        hot = self.snap_points()[2] if points else None
        if hot is not None:
            if side in ("left", "right"): y = hot
            else: x = hot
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

    def hit_rect(self):
        """The part of the window that takes the mouse: pill + margin; a hidden pill only a strip at the screen edge."""
        pr, m = self.pill_rect()[0], round(16 * self.k)
        r = pr.adjusted(-m, -m, m, m).toAlignedRect()
        if not (self.hide and self.op < 0.01): return r
        g, side, ox, oy = self.screen_geo(), self.side(), self.x(), self.y()
        if side == "right": r.setLeft(g.right() + 1 - ox - STRIP)
        elif side == "left": r.setRight(g.left() - ox + STRIP - 1)
        elif side == "bottom": r.setTop(g.bottom() + 1 - oy - STRIP)
        elif side == "top": r.setBottom(g.top() - oy + STRIP - 1)
        else: r = pr.toAlignedRect()
        return r

    def menu_open(self):
        return bool(self.menu and self.menu.isVisible())

    # ---- mouse: drag to move, double-click to reset, scroll for the next style, hover for the last text ----------
    def enterEvent(self, ev):
        self.hover, self.hover_t = True, self.t

    def leaveEvent(self, ev=None):
        self.hover, self.note_grace = False, time.time() + 0.3     # time to cross the gap onto the note (to fix it)

    def wheelEvent(self, ev):
        d = ev.angleDelta(); self.wheel += d.y() or d.x(); ev.accept()
        while abs(self.wheel) >= 120:                        # one notch = one step (touchpads send small deltas)
            step = 1 if self.wheel < 0 else -1; self.wheel += 120 * step
            names = list(styles.STYLES); self.set_style(names[(names.index(self.style) + step) % len(names)])

    def mousePressEvent(self, ev):
        self.note.hide()
        if ev.button() == Qt.MouseButton.LeftButton:
            self.drag = ev.globalPosition().toPoint() - self.anchor
        elif ev.button() == Qt.MouseButton.RightButton:
            self.open_menu(ev.globalPosition().toPoint())

    def mouseMoveEvent(self, ev):
        if self.drag is not None:
            self.anchor = ev.globalPosition().toPoint() - self.drag; self.place()
            side, pts, hot = self.snap_points()
            if side: self.ticks.show_for(self.screen_geo(), side, pts, hot)
            else: self.ticks.hide()

    def mouseReleaseEvent(self, ev):
        if self.drag is not None:
            self.drag = None; self.ticks.hide(); self.snap(points=True); self.place(); self.save()

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton: self.reset()

    def reset(self):
        self.anchor = self.default(); self.place(); self.save()

    # ---- right-click menu ---------------------------------------------------------------------------------------
    def open_menu(self, pos):
        self.close_menu()
        s, m = self.settings, StayMenu()
        m.setWindowFlags(m.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        m.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground); m.setStyleSheet(MENU_CSS)
        self.stats_act = m.addAction(""); self.stats_act.setEnabled(False); self.show_stats(True)   # header, from stats
        hf = QFont(); hf.setPixelSize(11); self.stats_act.setFont(hf)
        m.addAction("Open stats…", lambda: out("open stats"))
        m.addSeparator()
        def toggle(label, key, on, off):
            a = m.addAction(label); a.setCheckable(True); a.setChecked(bool(s[key]))
            a.toggled.connect(lambda v: (s.__setitem__(key, v), out(on if v else off)))   # optimistic
        toggle("Pause dictation", "paused", "pause", "resume")
        toggle("Keep filler words (uh, um)", "fillers", "fillers keep", "fillers drop")
        toggle("Format times (4:30)", "numbers", "numbers on", "numbers off")
        toggle("Pause music while dictating", "media", "media on", "media off")
        toggle("Play start/stop sounds", "sounds", "sounds on", "sounds off")
        toggle("Press Enter after pasting", "enter", "enter on", "enter off")
        toggle("Voice commands (new line, send it, scratch that)", "commands", "commands on", "commands off")
        m.addAction("Paste last dictation", lambda: out("repaste")).setEnabled(bool(s["has_last"]))
        m.addAction("Fix last dictation…", self.open_fixer).setEnabled(bool(self.last))
        if s.get("voice_filter"):
            m.addAction("Paste last without voice filter", lambda: out("repaste unfiltered")).setEnabled(bool(s.get("has_unfiltered")))
        def submenu(title):
            sm = StayMenu(title, m); m.addMenu(sm); sm.setStyleSheet(MENU_CSS); sm.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            sm.setWindowFlags(sm.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
            sm.hovered.connect(lambda _: self.menu_timer.start()); return sm, QActionGroup(sm)
        def choice(sm, grp, name, cur, fn):
            a = sm.addAction(name); a.setCheckable(True); a.setChecked(name == cur); grp.addAction(a)
            a.triggered.connect(lambda _: fn(name))
        keys = {**KEYS, **(s["keys"] if isinstance(s["keys"], dict) else {})}
        km, _ = submenu("Keys")                                   # voxel asks for the new keys with a msg
        for label, which, val in (("Dictate", "hold", keys["hold"]), ("Dictate (2nd)", "hold2", keys["hold2"] or "none"),
                                  ("Paste again", "repaste", f"{keys['hold']}+{keys['repaste']}"),
                                  ("Cancel", "cancel", keys["cancel"])):
            km.addAction(f"{label}: {val}…", lambda which=which: out(f"capture {which}"))
        if keys["hold2"]: km.addAction("Remove 2nd dictate key", lambda: out("clear hold2"))
        m.addSeparator()
        sm, grp = submenu("Style"); last_group = None
        for name, (group, *_rest) in styles.STYLES.items():
            if group != last_group:
                if last_group: sm.addSeparator()
                sm.addSection(group); last_group = group
            choice(sm, grp, name, self.style, self.set_style)
        for title, key, opts in (("Size", "size_name", SIZES), ("Accent", "accent", styles.ACCENTS)):
            sm, grp = submenu(title)
            for name in opts: choice(sm, grp, name, getattr(self, key), lambda n, key=key: self.set_pref(key, n))
        sm, grp = submenu("Idle visibility")
        cur = next((n for n, v in IDLE_VIS.items() if v == self.idle_opacity), None)
        for name in IDLE_VIS:
            choice(sm, grp, name, cur, lambda n: (setattr(self, "idle_opacity", IDLE_VIS[n]), self.save()))
        for label, key in (("Hide when idle", "hide"), ("Show live text", "live")):
            a = m.addAction(label); a.setCheckable(True); a.setChecked(getattr(self, key))
            a.toggled.connect(lambda v, key=key: (setattr(self, key, v), self.save()))
        m.addSeparator()
        m.addAction("Edit word list…", self.edit_words)
        hm, grp = submenu("History")
        hm.addAction("Open history", lambda: self.xdg_open(HISTORY))
        hm.addSection("Keep for")
        days = s.get("history_days", 30)
        for label, n in (("1 day", 1), ("7 days", 7), ("30 days", 30), ("Forever", 0)):
            choice(hm, grp, label, {1: "1 day", 7: "7 days", 30: "30 days", 0: "Forever"}.get(days), lambda _, n=n: out(f"history {n}"))
        hm.addSeparator()
        cm = StayMenu("Clear history", hm); hm.addMenu(cm); cm.setStyleSheet(MENU_CSS)
        cm.setWindowFlags(cm.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        cm.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        cm.addAction("Delete all dictations", lambda: out("clear history"))
        xm, _ = submenu("Experimental")
        a = xm.addAction("Only my voice (voice match + loudness)"); a.setCheckable(True); a.setChecked(bool(s.get("voice_filter")))
        a.toggled.connect(lambda v: (s.__setitem__("voice_filter", v), out("voicefilter on" if v else "voicefilter off")))
        m.addAction("Reset position", self.reset)
        m.hovered.connect(lambda _: self.menu_timer.start())          # any interaction restarts the 8 s
        m.aboutToHide.connect(self.menu_timer.stop); m.aboutToHide.connect(self.shield.hide)
        self.shield.setGeometry(self.screen_geo()); self.shield.show()
        self.menu = m; m.popup(self.menu_pos(m, pos)); self.menu_timer.start()
        out("stats")                                                   # the reply updates the header

    def menu_pos(self, m, cursor):
        """Next to the pill, on the side facing into the screen; at the cursor when the pill floats."""
        sz, g, side = m.sizeHint(), self.screen_geo(), self.side()
        r = self.pill_rect()[0].translated(QPointF(self.mapToGlobal(QPoint(0, 0)))).toAlignedRect()
        x, y = {"right": (r.left() - 10 - sz.width(), r.center().y() - sz.height() // 2),
                "left": (r.right() + 10, r.center().y() - sz.height() // 2),
                "bottom": (r.center().x() - sz.width() // 2, r.top() - 10 - sz.height()),
                "top": (r.center().x() - sz.width() // 2, r.bottom() + 10)}.get(side, (cursor.x(), cursor.y()))
        return QPoint(max(g.left() + 4, min(x, g.right() - sz.width() - 4)),
                      max(g.top() + 4, min(y, g.bottom() - sz.height() - 4)))

    def close_menu(self):
        self.shield.hide(); self.stats_act = None
        if self.menu: self.menu.close(); self.menu.deleteLater(); self.menu = None

    def show_stats(self, opening=False):
        """Menu header: "812 words today · ~14 min saved"; hidden until voxel has sent stats. Never appears in an
        open menu (the rows would jump under the mouse): stats are also asked for at startup."""
        a, st = self.stats_act, self.stats
        if not a: return
        try:
            text = f"{int(st['words_today']):,} words today"
            if float(st.get("minutes_saved_today") or 0) >= 1: text += f" · ~{round(float(st['minutes_saved_today']))} min saved"
        except (TypeError, KeyError, ValueError): text = ""
        a.setText(text); a.setVisible(bool(text) and (opening or a.isVisible()))

    def open_fixer(self):
        if not self.last: return
        self.close_menu()
        if self.fixer: self.fixer.close()
        f = self.fixer = Fixer(self.last, self.fixed)
        f.destroyed.connect(lambda: setattr(self, "fixer", None) if self.fixer is f else None)
        f.move(self.menu_pos(f, QCursor.pos())); f.show()

    def fixed(self, old, new):
        out("fix " + json.dumps({"old": old, "new": new})); self.last = new

    def edit_words(self):
        if not os.path.exists(WORDS):
            os.makedirs(os.path.dirname(WORDS), exist_ok=True)
            open(WORDS, "w").write('# one word or "wrong => right" per line\n')
        self.xdg_open(WORDS)

    @staticmethod
    def xdg_open(path):    # never inherit our stdout: that is the channel to voxel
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
        if cmd == "last":
            self.last = arg.strip()
            if self.last and self.bubble.isVisible() and self.partial: self.bubble.set_text(self.last)  # final text
            return
        if cmd == "partial":
            self.partial = arg.strip()
            if self.partial: self.bubble.set_text(self.partial)
            else: self.bubble.op = 0.0; self.bubble.hide()             # new recording / cancelled
            return
        if cmd == "stats":
            try:
                v = json.loads(arg)
                if isinstance(v, dict): self.stats = v; self.show_stats()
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
        s = self.shown_state()
        moving = s not in ("idle", "paused") or self.drag is not None
        awake = moving or self.hover or self.menu_open()
        if awake or s != "idle": self.idle_t = self.t
        goal = 1.0 if awake else 0.0 if self.hide else self.idle_opacity if self.t - self.idle_t > 4 else 1.0
        if abs(goal - self.op) > 0.005:
            self.op += (goal - self.op) * (0.3 if goal > self.op else 0.08); moving = True
        else: self.op = goal
        if self.note.isVisible() and (s not in ("idle", "paused") or self.bubble.isVisible()   # pill grows: get out of its way
                                      or not (self.hover or self.note.underMouse() or time.time() < self.note_grace)):
            self.note.hide()
        if self.hover and not self.note.isVisible() and self.t - self.hover_t > 0.4 and not (moving or self.menu_open()
                                                                                         or self.bubble.isVisible()):
            pr = self.pill_rect()[0].translated(self.x(), self.y())
            self.note.show_at(self.last or "No dictation yet", pr, self.side(), self.screen_geo(), 16 * self.k + 4)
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
        self.tick_bubble()
        r = self.hit_rect()                                  # pill + glow/grab margin; rest clicks through
        if r != self.mask_:
            self.mask_ = r; self.setMask(QRegion(r)); moving = True
        if moving or self.isVisible() != self._shown:          # settled idle pill: no repaints (saves CPU)
            self._shown = self.isVisible(); self.update()

    def tick_bubble(self):
        """Live text: fades in beside the pill while recording/busy, out LIVE_LINGER s after that. Idle: no work."""
        b, now = self.bubble, time.time()
        if self.state in ("rec", "lock", "busy"): self.live_t = now
        want = self.live and bool(self.partial) and now - self.live_t < LIVE_LINGER
        if not want and not b.isVisible(): return
        goal = 1.0 if want else 0.0
        if b.op != goal:
            b.op = goal if abs(goal - b.op) < 0.05 else b.op + (goal - b.op) * 0.25
            if b.op == 0.0: b.hide(); return
            b.update()
        elif b.painted_k < 1: b.update()                               # newest words still fading in
        beside(b, self.pill_rect()[0].translated(self.x(), self.y()), self.side(), self.screen_geo(), 16 * self.k + 4)
        if not b.isVisible(): b.show()

    def paintEvent(self, _):
        if self.op < 0.005: return
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.setPen(Qt.PenStyle.NoPen)
        c, (r, vert), k = self.cur, self.pill_rect(), self.k
        p.setOpacity(self.op)
        if self.state == "msg":                              # notes look the same in every style
            rad = min(r.width(), r.height()) / 2; path = QPainterPath(); path.addRoundedRect(r, rad, rad)
            p.fillPath(path, QColor(14, 14, 16, 235)); p.setPen(QColor(255, 255, 255, 30)); p.drawPath(path)
            p.setPen(QColor(255, 255, 255, 235)); p.setFont(self.font_); p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text)
            return
        (il, it), (al, at) = self.size("idle"), self.size("active")
        if k != 1:                                           # styles draw at Medium size; scale around the pill
            ctr = r.center(); p.translate(ctr); p.scale(k, k); p.translate(-ctr)
            r = QRectF(0, 0, r.width() / k, r.height() / k); r.moveCenter(ctr)
        f = styles.Frame()
        f.r, f.vert, f.side, f.state, f.t = r, vert, self.side(), self.shown_state(), self.t * 1000
        f.grown = max(0.0, min(1.0, (c["h"] - it) / ((at - it) or 1)))
        f.a = max(0.0, min(1.0, (f.grown - 0.6) / 0.4))
        f.lv, f.L, f.T, f.accent = min(1.0, self.level), c["w"] / k, c["h"] / k, styles.ACCENTS[self.accent]
        f.red, f.amb = max(0.0, min(1.0, c["red"])), max(0.0, min(1.0, c["amb"]))
        f.bars, f.peaks, f.hist, f.st, f.edge_gap, f.clock = self.bars, self.peaks, self.hist, self.st, EDGE_GAP / k, self.clock
        styles.STYLES[self.style][3](p, f)


def main():
    app = QApplication(sys.argv[:1])
    pill = Pill(); pill.show()
    if "--demo" in sys.argv:                                 # cycle through every state
        steps = [(0, "idle"), (1500, "rec")] + [(1500 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(40)] \
            + [(5600, "busy"), (7000, "idle"), (8000, "nope"), (9500, "msg copied to clipboard: press ctrl+v"), (12500, "rec"),
               (13500, "lock")] + [(13600 + i * 100, f"lvl {abs(math.sin(i / 3)):.2f}") for i in range(30)] \
            + [(16800, "idle"), (17500, "paused"), (20000, "idle"), (20000, "last hello from the demo: hover the pill "
               "for a moment and the last dictation shows up here, wrapped to four lines at most and cut off with an "
               "ellipsis when it is longer than that")]
        pill.save = lambda: None                                       # the demo never touches overlay.json
        if len(sys.argv) > 2: pill.style = sys.argv[2]                 # uv run overlay.py --demo "Ember Dot"
        for ms, cmd in steps: QTimer.singleShot(ms, lambda c=cmd: pill.command(c))
        QTimer.singleShot(20200, lambda: setattr(pill, "hover", True))  # pretend the mouse is on it
        QTimer.singleShot(23000, pill.leaveEvent)
        for i, (size, accent) in enumerate([("Small", "Blue"), ("Large", "Green"), ("Medium", "Red")]):
            QTimer.singleShot(23500 + i * 2500, lambda s=size, a=accent: (pill.set_pref("size_name", s),
                                                                          pill.set_pref("accent", a)))
        QTimer.singleShot(31500, app.quit)
    else:
        buf = b""
        def read():
            nonlocal buf
            data = os.read(0, 4096)
            if not data: app.quit(); return                  # voxel went away
            buf += data
            *lines, buf = buf.split(b"\n")
            for l in lines: pill.command(l.decode(errors="replace"))
        sn = QSocketNotifier(0, QSocketNotifier.Type.Read); sn.activated.connect(read)
        out("stats")                                         # so the menu header is there the first time
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
