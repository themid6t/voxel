"""Pill styles for overlay.py. Each style: idle and active size (length along the pill, thickness) and a draw
function. Draw functions get the QPainter and a Frame describing this frame (rect, orientation, state, mic level...).
Shared states drawn the same way by every style: 'nope' (red blip), 'paused' (amber), 'msg' (text, in overlay.py)."""
import math
from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QColor, QPainterPath, QPen, QLinearGradient, QRadialGradient, QFont


class Frame:
    """What a style needs to draw one frame. t is in milliseconds. st holds per-style animation memory."""
    __slots__ = ("r", "vert", "side", "state", "t", "a", "lv", "grown", "L", "T", "red", "amb", "bars", "peaks",
                 "hist", "st", "edge_gap", "clock", "accent")


def col(r, g, b, a):
    return QColor(int(r), int(g), int(b), int(255 * max(0.0, min(1.0, a))))


# Recording accent: the dot/core colour. Every recording colour in the styles is written for Red and goes
# through tint(), which turns its hue/saturation by as much as the chosen accent differs from Red.
# 'nope' red and 'paused' amber are not accents and stay as they are.
ACCENTS = {"Red": (255, 70, 70), "Amber": (255, 165, 50), "White": (240, 240, 240), "Blue": (80, 150, 255),
           "Green": (70, 220, 120)}
RED = ACCENTS["Red"]


def tint(f, r, g, b):
    if f.accent == RED: return r, g, b                                  # exactly the original look
    h, s, v, _ = QColor(int(r), int(g), int(b)).getHsvF(); ah, asat, _, _ = QColor(*f.accent).getHsvF()
    c = QColor.fromHsvF((h + max(ah, 0.0)) % 1, min(1.0, s * asat / (185 / 255)), v)   # red: hue 0, sat 185/255
    return c.red(), c.green(), c.blue()


def acc(f, r, g, b, a): return col(*tint(f, r, g, b), a)


def rounded(x, y, w, h, r):
    path = QPainterPath(); r = min(r, w / 2, h / 2); path.addRoundedRect(QRectF(x, y, w, h), r, r); return path


def pill_path(f, radius=None):
    r = f.r; rad = min(r.width(), r.height()) / 2 if radius is None else radius
    return rounded(r.x(), r.y(), r.width(), r.height(), rad)


def base_fill(f, a):
    """Near-black, tinted red for 'heard nothing' and amber for 'paused'."""
    r, m = f.red, f.amb
    return col(14 + 210 * r + 216 * m, 14 + 34 * r + 130 * m, 16 + 36 * r + 4 * m, a)


def edge(f, a):
    return col(255, 255 - 155 * f.red - 40 * f.amb, 255 - 155 * f.red - 150 * f.amb, a + 0.25 * f.amb)


def capsule(p, f, fill=None, stroke=None, radius=None):
    path = pill_path(f, radius)
    p.fillPath(path, fill or base_fill(f, 0.55 + 0.37 * f.grown))
    p.setPen(QPen(stroke or edge(f, 0.22 - 0.1 * f.grown), 1)); p.drawPath(path); p.setPen(Qt.PenStyle.NoPen)
    return path


def glow(p, path, c, strength):
    """Soft outer glow: widening, fading strokes around the path."""
    for k in range(6, 0, -1):
        w = 1 + strength * k / 6 * 2
        p.setPen(QPen(QColor(c.red(), c.green(), c.blue(), int(c.alpha() * 0.18 * (1 - k / 7))), w)); p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)


def to_local(p, f):
    p.translate(f.r.center())
    if f.vert: p.rotate(90)


def live(f): return f.state in ("rec", "lock")
def breathe(f): return 0.6 + 0.4 * math.sin(f.t * 0.003) if f.state == "lock" else 1.0
def dot_glow(f): return 0.45 + 0.55 * (0.5 + 0.5 * math.sin(f.t * 0.003)) if f.state == "lock" else 1.0
def warm(f, x): return tint(f, 255, 80 + 100 * x, 60 - 10 * x)          # x: 0 red .. 1 amber (for Red)


def circle(p, cx, cy, rad, c):
    p.setBrush(c); p.drawEllipse(QPointF(cx, cy), rad, rad)


def sample(f, i, n): return f.bars[round(i * 10 / max(1, n - 1))]


def bars_and_dot(p, f, dot=True, color=None, extra=0):
    BW, GAP, DOT, DG, n = 3, 3, 5, 7, 11
    bars_w = n * BW + (n - 1) * GAP
    start = -(DOT + DG + bars_w + extra) / 2
    if dot:
        circle(p, start + DOT / 2, 0, DOT / 2, acc(f, 255, 70, 70, f.a * dot_glow(f)))
        x0 = start + DOT + DG
    else:
        x0 = start + (DOT + DG) / 2
    for i, b in enumerate(f.bars):
        k = min(1.0, b * 1.5); bw = 2 + min(1.0, k * 4) * (BW - 2); h = bw + k * (f.T - 12)
        p.setBrush(color(i, k) if color else col(255, 255, 255, f.a * (0.55 + 0.45 * min(1.0, k * 4))))
        p.drawRoundedRect(QRectF(x0 + i * (BW + GAP) + (BW - bw) / 2, -h / 2, bw, h), bw / 2, bw / 2)
    return x0 + bars_w


def busy_dots(p, f, rgb=(255, 255, 255), scale=1.0):
    for i in range(7):
        s = 0.5 + 0.5 * math.sin(f.t * 0.008 - i * 0.8); d = (3 + 1.5 * s) * scale
        circle(p, (-27 + i * 9) * scale, 0, d / 2, col(*rgb, f.a * (0.3 + 0.7 * s)))


def live_or_busy(p, f, **kw):
    busy_rgb = kw.pop("busy", (255, 255, 255))
    if live(f): bars_and_dot(p, f, **kw)
    elif f.state == "busy": busy_dots(p, f, busy_rgb)


# ---- the original set ---------------------------------------------------------------------------------------------
def d_current(p, f):
    capsule(p, f)
    if f.a > 0: to_local(p, f); live_or_busy(p, f)


def d_frosted(p, f):
    path = pill_path(f)
    p.fillPath(path, base_fill(f, 0.7) if f.red > 0.05 or f.amb > 0.05 else col(70, 74, 86, 0.45 + 0.2 * f.grown))
    r = f.r
    g = QLinearGradient(r.left(), 0, r.right(), 0) if f.vert else QLinearGradient(0, r.top(), 0, r.bottom())
    g.setColorAt(0, col(255, 255, 255, 0.16)); g.setColorAt(0.5, col(255, 255, 255, 0.02)); g.setColorAt(1, col(255, 255, 255, 0))
    p.fillPath(path, g); p.setPen(QPen(col(255, 255, 255, 0.28), 1)); p.drawPath(path); p.setPen(Qt.PenStyle.NoPen)
    if f.a > 0: to_local(p, f); live_or_busy(p, f)


def ember_bar_color(f):
    return lambda i, k: acc(f, 255, 90 + 9 * i, 70 - i, f.a * (0.5 + 0.5 * min(1.0, k * 4)))


def d_ember(p, f):
    path = pill_path(f)
    if live(f): glow(p, path, acc(f, 255, 80, 60, 0.9), (4 + 18 * f.lv) * breathe(f))
    capsule(p, f, stroke=acc(f, 255, 90, 70, 0.35 + 0.6 * f.lv) if live(f) else None)
    if f.a <= 0: return
    to_local(p, f)
    if live(f): bars_and_dot(p, f, dot=False, color=ember_bar_color(f))
    elif f.state == "busy": busy_dots(p, f, tint(f, 255, 170, 90))


def d_halo(p, f):
    c = f.r.center(); R = min(f.r.width(), f.r.height()) / 2
    path = QPainterPath(); path.addEllipse(c, R, R)
    p.fillPath(path, base_fill(f, 0.6 + 0.32 * f.grown)); p.setPen(QPen(edge(f, 0.25 - 0.1 * f.grown), 1)); p.drawPath(path)
    if f.a <= 0: p.setPen(Qt.PenStyle.NoPen); return
    ring = QRectF(c.x() - (R - 6), c.y() - (R - 6), 2 * (R - 6), 2 * (R - 6))
    if live(f):
        p.setPen(QPen(col(255, 255, 255, f.a * 0.35), 1.5)); p.drawEllipse(ring); p.setPen(Qt.PenStyle.NoPen)
        circle(p, c.x(), c.y(), 3.5 + 8 * f.lv, acc(f, 255, 70, 70, f.a))
        if f.state == "lock":
            p.setPen(QPen(acc(f, 255, 70, 70, f.a * 0.8), 2)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(ring, 90 * 16, -int(360 * 16 * ((f.t * 0.0004) % 1)))
    elif f.state == "busy":
        pen = QPen(col(255, 255, 255, f.a), 2); pen.setCapStyle(Qt.PenCapStyle.RoundCap); p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawArc(ring, -int(math.degrees(f.t * 0.006) * 16) % (360 * 16), -int(103 * 16))
    p.setPen(Qt.PenStyle.NoPen)


def d_scope(p, f):
    capsule(p, f)
    if f.a <= 0: return
    to_local(p, f)
    L, T = f.L, f.T; x0, x1, amp = -L / 2 + 22, L / 2 - 12, (T - 10) / 2
    if live(f):
        circle(p, -L / 2 + 13, 0, 2.5, acc(f, 255, 70, 70, f.a * dot_glow(f)))
        path = QPainterPath(); n = 60
        for i in range(n + 1):
            q = i / n; x = x0 + (x1 - x0) * q; env = math.sin(math.pi * q); lvl = f.hist[int(q * (len(f.hist) - 1))]
            y = math.sin(q * 26 + f.t * 0.02) * math.sin(q * 9 - f.t * 0.007) * amp * min(1.0, lvl * 1.4) * env
            path.lineTo(x, y) if i else path.moveTo(x, y)
        p.setPen(QPen(col(255, 255, 255, f.a), 1.6)); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path)
    elif f.state == "busy":
        pos = x0 + (x1 - x0) * ((f.t * 0.0012) % 1)
        p.setPen(QPen(col(255, 255, 255, f.a * 0.35), 1.2)); p.drawLine(QPointF(x0, 0), QPointF(x1, 0)); p.setPen(Qt.PenStyle.NoPen)
        g = QRadialGradient(QPointF(pos, 0), 10); g.setColorAt(0, col(255, 255, 255, f.a)); g.setColorAt(1, col(255, 255, 255, 0))
        p.fillRect(QRectF(pos - 10, -6, 20, 12), g)
    p.setPen(Qt.PenStyle.NoPen)


def d_led(p, f):
    capsule(p, f)
    if f.a <= 0: return
    to_local(p, f)
    cols, rows, step = 11, 5, 5.6; x0 = -(cols - 1) * step / 2 + 4
    if live(f): circle(p, x0 - 11, 0, 2.5, acc(f, 255, 70, 70, f.a * dot_glow(f)))
    for c in range(cols):
        v = (0.5 if abs(c - ((f.t * 0.012) % (cols + 4) - 2)) < 1 else 0) if f.state == "busy" else min(1.0, f.bars[c] * 1.6)
        lit = round(v * rows); peak = min(rows, round(min(1.0, f.peaks[c] * 1.6) * rows))
        for r in range(rows):
            on = abs(r - (rows - 1) / 2) < lit / 2 + 0.01
            top = r in (0, rows - 1) and peak >= rows and on
            circle(p, x0 + c * step, (r - (rows - 1) / 2) * step, 1.5,
                   acc(f, 255, 70, 70, f.a) if top else col(255, 255, 255, f.a * (0.95 if on else 0.12)))


def d_timer(p, f):
    capsule(p, f)
    if f.a <= 0: return
    to_local(p, f)
    if live(f):
        end = bars_and_dot(p, f, extra=26)
        s = int((f.t - f.clock) / 1000); txt = f"{s // 60}:{s % 60:02d}"
        p.save(); p.translate(end + 15, 0)
        if f.vert: p.rotate(-90)
        font = QFont(); font.setPixelSize(10); font.setWeight(QFont.Weight.Medium); p.setFont(font)
        p.setPen(col(255, 255, 255, f.a * 0.75)); p.drawText(QRectF(-16, -8, 32, 16), Qt.AlignmentFlag.AlignCenter, txt)
        p.restore(); p.setPen(Qt.PenStyle.NoPen)
    elif f.state == "busy": busy_dots(p, f)


def d_notch(p, f):
    r, g = f.r, f.edge_gap; rad = min(r.width(), r.height()) / 2
    x, y, w, h = r.x(), r.y(), r.width(), r.height()
    if f.side == "right": w += g
    elif f.side == "left": x -= g; w += g
    elif f.side == "bottom": h += g
    elif f.side == "top": y -= g; h += g
    path = rounded(x, y, w, h, rad)
    if f.side:                                          # square the corners that touch the screen edge
        path = path.united(rounded(*{"right": (x + w / 2, y, w / 2, h), "left": (x, y, w / 2, h),
                                     "bottom": (x, y + h / 2, w, h / 2), "top": (x, y, w, h / 2)}[f.side], 0))
    p.fillPath(path, base_fill(f, 0.7 + 0.25 * f.grown)); p.setPen(QPen(edge(f, 0.18 - 0.08 * f.grown), 1)); p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)
    if f.a > 0: to_local(p, f); live_or_busy(p, f)


def d_ink(p, f):
    r = f.red
    capsule(p, f, fill=col(238 - 10 * r, 238 - 170 * r, 232 - 160 * r, 0.75 + 0.22 * f.grown) if f.amb < 0.05 else None,
            stroke=col(0, 0, 0, 0.25))
    if f.a > 0:
        to_local(p, f)
        live_or_busy(p, f, busy=(25, 27, 32), color=lambda i, k: col(25, 27, 32, f.a * (0.5 + 0.5 * min(1.0, k * 4))))


def d_outline(p, f):
    path = pill_path(f)
    p.fillPath(path, base_fill(f, 0.8) if f.red > 0.05 or f.amb > 0.05 else col(10, 10, 12, 0.28))
    p.setPen(QPen(col(255, 255, 255, 0.9) if live(f) else col(255, 255, 255, 0.45 + 0.25 * f.grown),
                  1 + 2.2 * f.lv if live(f) else 1.2))
    p.drawPath(path); p.setPen(Qt.PenStyle.NoPen)
    if f.a > 0: to_local(p, f); live_or_busy(p, f)


def d_bounce(p, f):
    capsule(p, f)
    if f.a <= 0: return
    to_local(p, f)
    if live(f):
        end = bars_and_dot(p, f, color=lambda i, k: col(255, 255, 255, f.a * 0.18)); x0 = end - 63
        for i, b in enumerate(f.bars):
            k = min(1.0, b * 1.5); hh = 2 + k * (f.T - 12); x = x0 + i * 6 + 1.5
            circle(p, x, -hh / 2, 1.8, col(255, 255, 255, f.a)); circle(p, x, hh / 2, 1.8, col(255, 255, 255, f.a))
    elif f.state == "busy": busy_dots(p, f)


def d_liquid(p, f):
    capsule(p, f)
    if f.a <= 0: return
    to_local(p, f)
    L, T, inset = f.L, f.T, 4
    if live(f):
        f.st["fill"] = f.st.get("fill", 0) + ((0.12 + 0.88 * f.lv) - f.st.get("fill", 0)) * 0.12
        x0, hh = -L / 2 + inset, T - 2 * inset; length = (L - 2 * inset) * f.st["fill"]
        p.save(); p.setClipPath(rounded(x0, -hh / 2, L - 2 * inset, hh, hh / 2))
        path = QPainterPath(); path.moveTo(x0, -hh / 2); y = -hh / 2
        while y <= hh / 2:
            path.lineTo(x0 + length + 3 * math.sin(y * 0.5 + f.t * 0.012) * min(1.0, f.lv * 2), y); y += 2
        path.lineTo(x0, hh / 2); path.closeSubpath()
        g = QLinearGradient(x0, 0, x0 + L, 0); g.setColorAt(0, acc(f, 255, 70, 70, f.a)); g.setColorAt(1, acc(f, 255, 140, 110, f.a))
        p.fillPath(path, g); p.restore()
        if f.state == "lock": circle(p, L / 2 - 10, 0, 2, col(255, 255, 255, f.a * (0.4 + 0.6 * (0.5 + 0.5 * math.sin(f.t * 0.003)))))
    elif f.state == "busy":
        f.st["fill"] = 0; busy_dots(p, f)


def d_split(p, f):
    T, gap = f.T, 3; on = f.state in ("rec", "lock", "busy") and f.grown >= 0.5
    if not on:
        capsule(p, f)
        if f.a <= 0: return
    to_local(p, f)
    if not on: return
    L = f.L; fill, stroke = base_fill(f, 0.92), QPen(col(255, 255, 255, 0.12), 1)
    cell = QPainterPath(); cell.addEllipse(QPointF(-L / 2 + T / 2, 0), T / 2, T / 2)
    body = rounded(-L / 2 + T + gap, -T / 2, L - T - gap, T, T / 2)
    for path in (cell, body): p.fillPath(path, fill); p.setPen(stroke); p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen); p.translate((T + gap) / 2, 0)
    if f.state == "busy": busy_dots(p, f); return
    p.translate(-(T + gap) / 2, 0); circle(p, -L / 2 + T / 2, 0, 4, acc(f, 255, 70, 70, f.a * dot_glow(f))); p.translate((T + gap) / 2, 0)
    bars_and_dot(p, f, dot=False)


# ---- small Ember / LED variants ------------------------------------------------------------------------------------
def warm_bars(p, f, n, bw, gap):
    total = n * bw + (n - 1) * gap; x0, max_h = -total / 2, f.T - 8
    for i in range(n):
        k = min(1.0, sample(f, i, n) * 1.6); h = bw + k * (max_h - bw)
        p.setBrush(col(*warm(f, 1 - k), f.a * (0.55 + 0.45 * min(1.0, k * 4))))
        p.drawRoundedRect(QRectF(x0 + i * (bw + gap), -h / 2, bw, h), bw / 2, bw / 2)


def ember_shell(p, f, radius=None):
    path = pill_path(f, radius)
    if live(f): glow(p, path, acc(f, 255, 80, 60, 0.9), (3 + 14 * f.lv) * breathe(f))
    p.fillPath(path, base_fill(f, 0.6 + 0.32 * f.grown))
    p.setPen(QPen(acc(f, 255, 90, 70, (0.35 + 0.6 * f.lv) * breathe(f)) if live(f) else edge(f, 0.22 - 0.1 * f.grown), 1))
    p.drawPath(path); p.setPen(Qt.PenStyle.NoPen)


def led_grid(p, f, cols, rows, step, rad, palette="white", red_dot=False):
    x0 = -(cols - 1) * step / 2 + (3 if red_dot else 0)
    if red_dot and live(f): circle(p, x0 - 8, 0, 2, acc(f, 255, 70, 70, f.a * breathe(f)))
    for c in range(cols):
        v = (0.6 if abs(c - ((f.t * 0.012) % (cols + 4) - 2)) < 1 else 0) if f.state == "busy" else min(1.0, sample(f, c, cols) * 1.7)
        lit = v * rows
        for r in range(rows):
            off = abs(r - (rows - 1) / 2); on = off < lit / 2 + 0.01
            q = off / ((rows - 1) / 2 or 1) if rows > 1 else 0
            c_ = col(255, 255, 255, f.a * 0.1) if not on else col(*warm(f, 1 - q), f.a) if palette == "ember" \
                else col(255, 255, 255, f.a * 0.95)
            circle(p, x0 + c * step, (r - (rows - 1) / 2) * step, rad, c_)


def d_ember_slim(p, f):
    ember_shell(p, f)
    if f.a <= 0: return
    to_local(p, f)
    if live(f): warm_bars(p, f, 7, 2.5, 3)
    elif f.state == "busy": busy_dots(p, f, tint(f, 255, 170, 90), 0.6)


def d_ember_tile(p, f):
    ember_shell(p, f, 7)
    if f.a <= 0: return
    to_local(p, f)
    if live(f): warm_bars(p, f, 5, 3, 3)
    elif f.state == "busy": busy_dots(p, f, tint(f, 255, 170, 90), 0.5)


def d_ember_dot(p, f):
    ember_shell(p, f)
    if f.a <= 0: return
    to_local(p, f)
    if live(f): warm_bars(p, f, 3, 2.5, 2.5)
    elif f.state == "busy":
        R = f.T / 2 - 4; pen = QPen(acc(f, 255, 170, 90, f.a), 1.8); pen.setCapStyle(Qt.PenCapStyle.RoundCap); p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawArc(QRectF(-R, -R, 2 * R, 2 * R), -int(math.degrees(f.t * 0.007) * 16) % 5760, -int(115 * 16))
        p.setPen(Qt.PenStyle.NoPen)


def d_ember_line(p, f):
    path, r = pill_path(f), f.r
    lin = (lambda: QLinearGradient(0, r.top(), 0, r.bottom())) if f.vert else (lambda: QLinearGradient(r.left(), 0, r.right(), 0))
    if live(f):
        glow(p, path, acc(f, 255, 80, 60, 0.95), (6 + 16 * f.lv) * breathe(f))
        g = lin(); a = 0.55 + 0.45 * f.lv
        g.setColorAt(0, acc(f, 255, 70, 60, a)); g.setColorAt(0.5, acc(f, 255, 170, 90, 0.6 + 0.4 * f.lv)); g.setColorAt(1, acc(f, 255, 70, 60, a))
        p.fillPath(path, g)
    elif f.state == "busy":
        q = (f.t * 0.0015) % 1; g = lin(); dim = acc(f, 255, 170, 90, 0.25)
        g.setColorAt(0, dim); g.setColorAt(max(0.0, q - 0.15), dim); g.setColorAt(q, acc(f, 255, 190, 120, 1))
        g.setColorAt(min(1.0, q + 0.15), dim); g.setColorAt(1, dim); p.fillPath(path, g)
    elif f.amb > 0.05:
        p.fillPath(path, col(255, 176, 60, 0.4 + 0.6 * f.amb))
    else:
        p.fillPath(path, col(255, 60, 60, 0.4 + 0.6 * f.red) if f.red > 0.05 else col(255, 255, 255, 0.35))


def d_led_slim(p, f):
    capsule(p, f, fill=base_fill(f, 0.6 + 0.32 * f.grown))
    if f.a > 0 and f.state not in ("idle", "nope", "paused"):
        to_local(p, f); led_grid(p, f, 11, 3, 4.2, 1.1, red_dot=True)


def d_led_row(p, f):
    capsule(p, f, fill=base_fill(f, 0.6 + 0.32 * f.grown))
    if f.a <= 0 or f.state in ("idle", "nope", "paused"): return
    to_local(p, f)
    n, step = 13, 4.6; mid = (n - 1) / 2
    f.st["row"] = f.st.get("row", 0) + ((0 if f.state == "busy" else min(1.0, f.lv * 1.3)) - f.st.get("row", 0)) * 0.3
    for i in range(n):
        off = abs(i - mid) / mid
        on = abs(i - ((f.t * 0.012) % (n + 4) - 2)) < 0.8 if f.state == "busy" else off <= f.st["row"] + 0.02
        rgb = tint(f, 255, 70, 70) if off > 0.8 else tint(f, 255, 170, 90) if off > 0.5 else (255, 255, 255)
        circle(p, (i - mid) * step, 0, 1.3, col(*rgb, f.a) if on else col(255, 255, 255, f.a * 0.12))


def d_led_square(p, f):
    capsule(p, f, fill=base_fill(f, 0.6 + 0.32 * f.grown), radius=6)
    if f.a <= 0 or f.state in ("idle", "nope", "paused"): return
    p.translate(f.r.center())                                       # square: never rotated
    n, step = 5, 4.6
    for c in range(n):
        v = (0.6 if abs(c - ((f.t * 0.008) % (n + 2) - 1)) < 0.7 else 0.2) if f.state == "busy" \
            else min(1.0, sample(f, c, n) * 1.8)
        lit = round(v * n)
        for r in range(n):
            on = (n - 1 - r) < lit; top = on and r == n - lit and lit >= 4
            circle(p, (c - 2) * step, (r - 2) * step, 1.3,
                   col(255, 255, 255, f.a * 0.1) if not on else acc(f, 255, 70, 70, f.a) if top else col(255, 255, 255, f.a * 0.95))


def d_led_ember(p, f):
    ember_shell(p, f)
    if f.a > 0 and f.state not in ("idle", "nope", "paused"):
        to_local(p, f); led_grid(p, f, 12, 4, 4.4, 1.2, palette="ember")


# name -> (menu group, idle (length, thickness), active (length, thickness), draw)
STYLES = {
    "Current":     ("Classic", (40, 8), (104, 32), d_current),
    "Frosted":     ("Classic", (44, 9), (108, 34), d_frosted),
    "Ember":       ("Classic", (40, 8), (104, 32), d_ember),
    "Halo":        ("Classic", (10, 10), (38, 38), d_halo),
    "Scope":       ("Classic", (40, 6), (110, 30), d_scope),
    "LED Meter":   ("Classic", (40, 8), (106, 34), d_led),
    "Timer":       ("Classic", (40, 8), (132, 32), d_timer),
    "Notch":       ("Classic", (44, 7), (108, 34), d_notch),
    "Ink":         ("Classic", (40, 8), (104, 32), d_ink),
    "Outline":     ("Classic", (40, 8), (104, 32), d_outline),
    "Bounce":      ("Classic", (40, 8), (104, 32), d_bounce),
    "Liquid":      ("Classic", (40, 8), (104, 30), d_liquid),
    "Split":       ("Classic", (40, 8), (118, 32), d_split),
    "Ember Slim":  ("Small", (30, 6), (70, 20), d_ember_slim),
    "Ember Tile":  ("Small", (26, 7), (54, 24), d_ember_tile),
    "Ember Dot":   ("Small", (8, 8), (24, 24), d_ember_dot),
    "Ember Line":  ("Small", (26, 3), (64, 5), d_ember_line),
    "LED Slim":    ("Small", (30, 6), (72, 20), d_led_slim),
    "LED Row":     ("Small", (30, 6), (70, 12), d_led_row),
    "LED Square":  ("Small", (9, 9), (30, 30), d_led_square),
    "LED Ember":   ("Small", (30, 6), (76, 22), d_led_ember),
}
DEFAULT = "Current"
