"""Custom-painted gauges and composite widgets used by the console window."""

import time

from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QTabWidget, QVBoxLayout, QWidget)

from command_center_py.config import CONTROLLER_LAYOUT, DEADZONE, FROZEN, ZERO_HOLD_S, ZERO_CLEAR_HOLD_S, MARK_REPEAT_S
from command_center_py.ui.theme import (MONO, PANEL, HEAD, WELL, BORDER, BORDER2, GRID, TEXT, BRIGHT,
                          MUTED, DIM, LABEL, ACCENT, WARN, DANGER, OFF, VALUE_PX, UNIT_PX, fs, mono, lab)


# ============================================================================
# PAINTED WIDGETS
# ============================================================================
class BipolarBar(QWidget):
    def __init__(self, height=18, knob=True):
        super().__init__()
        self.setFixedHeight(height)
        self.value, self.maxabs, self.color, self.knob = 0.0, 100.0, ACCENT, knob

    def set(self, value, color, maxabs=100.0):
        if (value, color, maxabs) == (self.value, self.color, self.maxabs):
            return                       # unchanged: no repaint (keeps the GUI thread free)
        self.value, self.color, self.maxabs = value, color, maxabs
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(r, 3, 3)
        cx = r.center().x()
        frac = max(-1.0, min(1.0, self.value / self.maxabs))
        half = (r.width() - 4) / 2
        inset = 2 if self.height() > 8 else 1
        fill = QRectF(cx, r.top() + inset, frac * half, r.height() - 2 * inset).normalized()
        c = QColor(self.color)
        c.setAlphaF(0.85)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(fill, 2, 2)
        p.setPen(QPen(QColor(GRID), 1))
        p.drawLine(QPointF(cx, r.top()), QPointF(cx, r.bottom()))
        if self.knob:
            kx = cx + frac * half
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(BRIGHT))
            p.drawRoundedRect(QRectF(kx - 2, 0, 4, self.height()), 2, 2)


class TriggerBar(QWidget):
    """One-sided 0..1 fill used for the analog L2 / R2 triggers."""

    def __init__(self, color):
        super().__init__()
        self.setFixedHeight(10)
        self.value, self.color = 0.0, color

    def set(self, value):
        value = max(0.0, min(1.0, value))
        if value == self.value:
            return
        self.value = value
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(r, 3, 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color))
        p.drawRoundedRect(QRectF(r.left() + 1, r.top() + 1, max(0.0, (r.width() - 2) * self.value), r.height() - 2), 2, 2)


class StickView(QWidget):
    def __init__(self, x_only=False):
        super().__init__()
        self.setFixedSize(84, 84)
        self.x = self.y = 0.0
        self.pressed = False
        self.x_only = x_only
        self.deadzone = DEADZONE     # dashed ring; the console sets it from the controller profile

    def set(self, x, y, pressed=False, deadzone=None):
        dz = self.deadzone if deadzone is None else deadzone
        if (x, y, pressed, dz) == (self.x, self.y, self.pressed, self.deadzone):
            return
        self.x, self.y, self.pressed, self.deadzone = x, y, pressed, dz
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(r, 4, 4)
        c = r.center()
        p.setPen(QPen(QColor("#1a2430"), 1))
        p.drawLine(QPointF(c.x(), r.top()), QPointF(c.x(), r.bottom()))
        p.drawLine(QPointF(r.left(), c.y()), QPointF(r.right(), c.y()))
        span = r.width() * 0.42
        dz = span * self.deadzone
        p.setPen(QPen(QColor(GRID), 1, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, dz, dz)
        if self.x_only:   # only X is used: draw the active track
            trk = QColor(ACCENT)
            trk.setAlpha(45)
            p.setPen(QPen(trk, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(c.x() - span, c.y()), QPointF(c.x() + span, c.y()))
        pos = QPointF(c.x() + self.x * span, c.y() - self.y * span)
        glow = QColor(ACCENT)
        glow.setAlpha(60)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(pos, 9, 9)
        p.setBrush(QColor(BRIGHT if self.pressed else ACCENT))
        p.drawEllipse(pos, 5, 5)


class VideoPane(QWidget):
    """Camera area with HUD. The live frame (from video.VideoReceiver) is drawn
    letterboxed underneath the HUD; with no frame, a placeholder and the stream status."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._bg = None
        self.frame = None              # QImage of the newest video frame, or None
        self.video_live = False        # False -> frame (if any) is the last one before the stream stopped
        self.video_status = "camera stream not connected"
        self.s = dict(roll=0.0, pitch=0.0, heading=0.0, depth=None, armed=False,
                      arm_progress=0.0, gain=50, clock="--:--:--", depth_unit="m", tilt=0,
                      start_btn="START")
        self.on_view_size = None       # (w, h, dpr) callback: the video receiver scales frames to fit
        self._view = None
        self._frame_t = 0.0            # when the last new frame arrived (monotonic s)

    def set_state(self, **kw):
        """HUD values. Repaints only if something changed; while live video is arriving the
        HUD is repainted with the next frame (<= 33 ms) instead of separately, so the video
        area is drawn once per frame, not once per frame plus once per UI tick."""
        changed = any(self.s.get(k) != v for k, v in kw.items())
        if not changed:
            return
        self.s.update(kw)
        if not (self.video_live and time.monotonic() - self._frame_t < 0.1):
            self.update()

    def set_video(self, frame, live, status):
        """frame: QImage or None. live: True while new frames keep arriving."""
        if frame is self.frame and live == self.video_live and status == self.video_status:
            return
        if frame is not self.frame:
            self._frame_t = time.monotonic()
        self.frame, self.video_live, self.video_status = frame, live, status
        self.update()

    def _report_view(self):
        dpr = self.devicePixelRatioF()
        view = (round(self.width() * dpr), round(self.height() * dpr), dpr)
        if view != self._view:
            self._view = view
            if self.on_view_size is not None:
                self.on_view_size(*view)

    def resizeEvent(self, e):
        self._bg = None
        super().resizeEvent(e)
        self._report_view()

    def _make_bg(self):
        w, h = self.width(), self.height()
        pm = QPixmap(w, h)
        pm.fill(QColor("#05070a"))
        p = QPainter(pm)
        g = QRadialGradient(QPointF(w * 0.5, h * 0.4), max(w, h) * 0.7)
        g.setColorAt(0.0, QColor("#123040"))
        g.setColorAt(0.45, QColor("#0a1a24"))
        g.setColorAt(1.0, QColor("#05090d"))
        p.fillRect(0, 0, w, h, g)
        p.setPen(QPen(QColor(255, 255, 255, 5), 1))
        for y in range(0, h, 3):
            p.drawLine(0, y, w, y)
        p.end()
        return pm

    def paintEvent(self, _):
        s = self.s
        w, h = self.width(), self.height()
        if self._bg is None:
            self._bg = self._make_bg()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._bg)
        cx, cy = w / 2, h / 2

        self._report_view()                # also catches a move to a screen with another scale
        if self.frame is not None and not self.frame.isNull():
            # live video, centred and letterboxed (aspect kept). The receiver already scaled
            # it to fit this area, so normally it is a straight copy; while the window is
            # being resized (old-size frame) it is scaled here until the next frame.
            ls = self.frame.deviceIndependentSize()
            fw, fh = ls.width(), ls.height()
            if abs(fw - w) <= 1.5 and fh <= h + 1.5 or abs(fh - h) <= 1.5 and fw <= w + 1.5:
                x, y = round((w - fw) / 2), round((h - fh) / 2)
                target = QRectF(x, y, fw, fh)
                p.drawImage(QPointF(x, y), self.frame)
            else:
                k = min(w / fw, h / fh)
                target = QRectF((w - fw * k) / 2, (h - fh * k) / 2, fw * k, fh * k)
                p.save()
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(target, self.frame)
                p.restore()
            if not self.video_live:
                # frozen on the last frame: dim it and say so
                p.fillRect(target, QColor(5, 7, 10, 150))
                p.setFont(mono(fs(13), QFont.Weight.Bold))
                p.setPen(QColor(DANGER))
                p.drawText(QRectF(0, cy + 70, w, fs(20)), Qt.AlignmentFlag.AlignHCenter, "VIDEO LOST")
                p.setFont(mono(fs(10)))
                p.setPen(QColor("#7c8b9c"))
                p.drawText(QRectF(0, cy + 70 + fs(22), w, fs(16)), Qt.AlignmentFlag.AlignHCenter,
                           self.video_status)
        else:
            # placeholder camera
            dimc = QColor("#2c4653")
            p.setPen(QPen(dimc, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(cx - 37, cy + 70, 74, 54), 8, 8)
            p.drawEllipse(QPointF(cx, cy + 97), 11, 11)
            p.setFont(mono(fs(11)))
            p.drawText(QRectF(0, cy + 132, w, fs(18)), Qt.AlignmentFlag.AlignHCenter, "NO VIDEO SOURCE")
            p.setFont(mono(fs(10)))
            p.drawText(QRectF(0, cy + 132 + fs(18), w, fs(16)), Qt.AlignmentFlag.AlignHCenter, self.video_status)

            # crosshair
            ch = QColor(ACCENT)
            ch.setAlpha(90)
            p.setPen(QPen(ch, 1))
            p.drawLine(QPointF(cx - 60, cy), QPointF(cx + 60, cy))
            p.drawLine(QPointF(cx, cy - 60), QPointF(cx, cy + 60))
            ch.setAlpha(130)
            p.setPen(QPen(ch, 1))
            p.drawEllipse(QPointF(cx, cy), 17, 17)

        # # arm state pill
        # armed = s["armed"]
        # pill = QRectF(22, 16, fs(108), fs(24))
        # p.setPen(QPen(QColor(ACCENT if armed else "#3a4653"), 1))
        # p.setBrush(QColor(10, 16, 22, 200))
        # p.drawRoundedRect(pill, 3, 3)
        # p.setFont(mono(fs(11), QFont.Weight.Bold))
        # p.setPen(QColor(ACCENT if armed else "#7c8b9c"))
        # p.drawText(pill, Qt.AlignmentFlag.AlignCenter, "ARMED" if armed else "DISARMED")

        # (the clock now lives in the toolbar, after LOSS; the heading in the IMU ATTITUDE panel)

        # attitude ball
        ar = QRectF(cx - 44, 14, 88, 88)
        p.save()
        path = QPainterPath()
        path.addEllipse(ar)
        p.setClipPath(path)
        p.translate(ar.center())
        p.rotate(-s["roll"])
        p.translate(0, max(-40.0, min(40.0, s["pitch"] * 1.4)))
        p.fillRect(QRectF(-120, -120, 240, 120), QColor("#1d4a63"))
        p.fillRect(QRectF(-120, 0, 240, 120), QColor("#3a2a16"))
        p.restore()
        ring = QColor(ACCENT)
        ring.setAlpha(90)
        p.setPen(QPen(ring, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(ar)
        p.setPen(QPen(QColor(WARN), 2))
        p.drawLine(QPointF(cx - 27, ar.center().y()), QPointF(cx + 27, ar.center().y()))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(WARN))
        p.drawEllipse(ar.center(), 3, 3)

        # hold-to-arm progress
        prog = s["arm_progress"]
        if prog > 0 and not s["armed"]:
            bar = QRectF(cx - 90, cy + 32, 180, 8)
            p.setPen(QPen(QColor(BORDER2), 1))
            p.setBrush(QColor(WELL))
            p.drawRoundedRect(bar, 3, 3)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ACCENT))
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * prog, bar.height()), 3, 3)
            p.setFont(mono(fs(11), QFont.Weight.Bold))
            p.setPen(QColor(ACCENT))
            p.drawText(QRectF(0, cy + 44, w, fs(18)), Qt.AlignmentFlag.AlignHCenter,
                       f"HOLD {s['start_btn']} TO ARM")


class LevelBarSOC(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)
        self.value = 0

    def set(self, value):
        if value == self.value:
            return
        self.value = value
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(r, 4, 4)
        g = QLinearGradient(r.left(), 0, r.right(), 0)
        g.setColorAt(0, QColor("#2a6f5c"))
        g.setColorAt(1, QColor(ACCENT if self.value > 25 else DANGER))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        w = (r.width() - 2) * max(0, min(100, self.value)) / 100
        if w < 1:                       # empty (e.g. below 12 V): draw no fill at all, not a sliver
            return
        rad = min(3.0, w / 2)           # corners never wider than the fill, so a short fill stays a clean pill
        p.drawRoundedRect(QRectF(r.left() + 1, r.top() + 1, w, r.height() - 2), rad, rad)


# ============================================================================
# COMPOSITE WIDGETS
# ============================================================================
class SectionHeader(QFrame):
    def __init__(self, title, right="", top_border=False):
        super().__init__()
        self.setObjectName("sechdr")
        self.setStyleSheet(f"QFrame#sechdr {{ background: {HEAD}; border-bottom: 1px solid {BORDER};"
                           + (f" border-top: 1px solid {BORDER};" if top_border else "") + " }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.addWidget(lab(title, fs(10), LABEL, QFont.Weight.Bold))
        lay.addStretch(1)
        self.right = lab(right, fs(10), MUTED)
        lay.addWidget(self.right)
        self.right.setVisible(bool(right))


class ThrusterRow(QWidget):
    def __init__(self, name, role):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)
        top = QHBoxLayout()
        self.name = lab(name, fs(11), DIM, QFont.Weight.DemiBold)
        self.name.setMinimumWidth(fs(46))     # same width as the % label so the role sits dead centre
        top.addWidget(self.name)
        top.addStretch(1)
        top.addWidget(lab(role, fs(10), MUTED))
        top.addStretch(1)
        self.val = lab("0%", fs(11), OFF, QFont.Weight.Bold, Qt.AlignmentFlag.AlignRight)
        self.val.setMinimumWidth(fs(46))
        top.addWidget(self.val)
        v.addLayout(top)
        self.bar = BipolarBar(10)
        v.addWidget(self.bar)
        self._col = None

    def set(self, pct):
        col = OFF if pct == 0 else (WARN if abs(pct) > 80 else ACCENT)
        self.val.setText(f"{pct:+d}%" if pct else "0%")
        if col != self._col:
            self._col = col
            self.val.setStyleSheet(f"color: {col}; background: transparent;")
        self.bar.set(pct, col)


class Chip(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self.setFont(mono(fs(10), QFont.Weight.DemiBold))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(fs(20))
        self._on = None
        self.set(False)

    def set(self, on):
        if on == self._on:
            return
        self._on = on
        if on:
            self.setStyleSheet(f"color: #04120d; background: {ACCENT}; border: 1px solid {ACCENT}; border-radius: 3px;")
        else:
            self.setStyleSheet(f"color: {MUTED}; background: {HEAD}; border: 1px solid {BORDER2}; border-radius: 3px;")


class MetricCard(QFrame):
    """Telemetry value card with an SI / IMP toggle.

    on_zero: (on_press, on_release) - if given, the card also gets a ZERO chip (used by DEPTH),
             wired to the button's pressed / released signals so it can be held. See set_zero().
    """
    def __init__(self, name, on_toggle, on_zero=None):
        super().__init__()
        self.imperial = False
        self.setObjectName("metric")
        self.setStyleSheet(f"QFrame#metric {{ background: {PANEL}; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.addWidget(lab(name, 9, MUTED))
        top.addStretch(1)
        self.zero_btn = None
        if on_zero is not None:
            self.zero_btn = QPushButton("ZERO")
            self.zero_btn.setFont(mono(9, QFont.Weight.DemiBold))
            self.zero_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.zero_btn.setFixedHeight(18)
            self.zero_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.zero_btn.pressed.connect(on_zero[0])
            self.zero_btn.released.connect(on_zero[1])
            top.addWidget(self.zero_btn)
            top.addSpacing(4)
        self.btn = QPushButton("SI")
        self.btn.setFont(mono(9, QFont.Weight.DemiBold))
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn.setFixedHeight(18)
        self.btn.clicked.connect(lambda: (self.set_imperial(not self.imperial), on_toggle()))
        self.btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        top.addWidget(self.btn)
        v.addLayout(top)
        self.val = QLabel("--")
        self.val.setFont(mono(VALUE_PX, QFont.Weight.Bold))
        v.addWidget(self.val)
        self._zero_state = None
        self.set_imperial(False)
        self.set_zero(False, 0.0)

    def set_zero(self, active, progress, hold_btn="✕"):
        """ZERO chip: same look as the SI / IMP chip; only the label changes (ZERO / REL).
        progress (0..1, the CROSS / A hold) fills the chip left to right like a loading bar."""
        if self.zero_btn is None or (active, round(progress, 2), hold_btn) == self._zero_state:
            return
        self._zero_state = (active, round(progress, 2), hold_btn)
        self.zero_btn.setText("REL" if active else "ZERO")
        self.zero_btn.setToolTip(
            f"Depth is relative to the zero point — click (or hold {hold_btn} {ZERO_CLEAR_HOLD_S:.0f} s) to clear"
            if active else f"Hold {ZERO_HOLD_S:.0f} s (here or {hold_btn}) to zero depth — the depth is averaged over the hold")
        if progress > 0:
            p = max(0.001, min(0.999, progress))
            bg = (f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2a6f5c, stop:{p:.3f} #2a6f5c, "
                  f"stop:{p + 0.001:.3f} {HEAD}, stop:1 {HEAD})")
        else:
            bg = HEAD
        self.zero_btn.setStyleSheet(
            f"QPushButton {{ padding: 0 6px; border: 1px solid {BORDER2}; border-radius: 3px; background: {bg};"
            f" color: {TEXT if progress > 0 else '#7c8b9c'}; }}"
            f"QPushButton:hover {{ border-color: {ACCENT}; color: {BRIGHT}; }}")


    def set_imperial(self, imp):
        self.imperial = imp
        self.btn.setText("IMP" if imp else "SI")
        if imp:
            self.btn.setStyleSheet(f"QPushButton {{ padding: 0 6px; border: 1px solid #4a5a2e; border-radius: 3px; background: {HEAD}; color: #c9d67a; }}"
                                   f"QPushButton:hover {{ border-color: {ACCENT}; color: {BRIGHT}; }}")
        else:
            self.btn.setStyleSheet(f"QPushButton {{ padding: 0 6px; border: 1px solid {BORDER2}; border-radius: 3px; background: {HEAD}; color: #7c8b9c; }}"
                                   f"QPushButton:hover {{ border-color: {ACCENT}; color: {BRIGHT}; }}")

    def set(self, si, si_unit, imp, imp_unit, color=BRIGHT):
        v, u = (imp, imp_unit) if self.imperial else (si, si_unit)
        self.val.setText(f'<span style="color:{color}">{v}</span>'
                         f'<span style="font-size:{UNIT_PX}px; color:{MUTED}; font-weight:500"> {u}</span>')


class StatusRow(QFrame):
    def __init__(self, name):
        super().__init__()
        self.setStyleSheet(f"QFrame#row {{ background: #10161d; border: 1px solid {BORDER}; border-radius: 3px; }}")
        self.setObjectName("row")
        h = QHBoxLayout(self)
        h.setContentsMargins(9, 5, 9, 5)
        h.setSpacing(8)
        self.dot = QLabel()
        self.dot.setFixedSize(7, 7)
        h.addWidget(self.dot)
        h.addWidget(lab(name, fs(11), DIM), 1)
        self.val = lab("--", UNIT_PX, TEXT, QFont.Weight.Bold)
        h.addWidget(self.val)
        self._last = None

    def set(self, value, color, alpha=1.0):
        """alpha (0..1) fades the value text only, e.g. to pulse LEAK; the dot stays solid."""
        alpha = round(alpha, 2)
        if (value, color, alpha) == self._last:
            return
        self._last = (value, color, alpha)
        self.dot.setStyleSheet(f"background: {color}; border-radius: 3px;")
        self.val.setText(value)
        c = QColor(color)
        self.val.setStyleSheet(f"color: rgba({c.red()}, {c.green()}, {c.blue()}, {round(alpha * 255)});"
                               " background: transparent;")


# ============================================================================
# CONTROLS GUIDE  (console Help > Controls Guide, and the main menu's CONTROLS GUIDE card)
# and the KEYBOARD MAP: one tab each in both (map_tabs)
# ============================================================================
# Button names per controller. SDL reports both pads with the same layout, so
# each Xbox button sits where the matching DualShock 3 button is.
CONTROLLER_MAPS = {
    "ds3": dict(title="Controller Map - Dualshock 3", short="DUALSHOCK 3", cross="✕", circle="○",
                l2="L2", r2="R2", l1="L1", r1="R1",
                start="START", sel="SEL", tri="△", sq="□"),
    "xbox": dict(title="Controller Map - Xbox", short="XBOX", cross="A", circle="B",
                 l2="LT", r2="RT", l1="LB", r1="RB",
                 start="MENU", sel="VIEW", tri="Y", sq="X"),
}


# Button-label layout in use right now ("ds3" or "xbox"). Starts from CONTROLLER_LAYOUT in
# config.py; the console's DUALSHOCK 3 / XBOX toggle changes it, and the main menu follows it.
# Kept for as long as the program runs (not saved to disk).
LAYOUT = {"kind": CONTROLLER_LAYOUT}


def key_chip(text, color=BRIGHT, border=GRID, px=11):
    """Small key-cap label, e.g. [L2] or [SPACE]."""
    c = lab(text, px, color)
    c.setStyleSheet(f"color: {color}; background: {HEAD}; border: 1px solid {border};"
                    f" border-radius: 2px; padding: 2px 6px;")
    c.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return c


def controller_map_body(kind, arm_hold_s, scale=1.0):
    """DRIVE / VEHICLE / CONSOLE button list for one controller ("ds3" or "xbox").

    Shared by the console's Help dialog and the main menu's CONTROLS GUIDE card.
    scale enlarges the text (the console uses its bigger font scale, the menu 1.0).
    """
    m = CONTROLLER_MAPS[kind]
    sections = [
        ("DRIVE", [
            (["L STICK"], "Forward / back + side to side", None),
            (["R STICK ←→"], "Rotate (yaw)", None),
            ([m["l2"], m["r2"]], "Descend / ascend · analog", None),
            ([m["l1"], m["r1"]], "Thrust gain down / up", None),
            (["D-PAD ↑↓"], "Camera tilt", None),
        ]),
        ("VEHICLE", [
            ([m["start"]], f"Hold {arm_hold_s:.0f} s to arm · tap to disarm", None),
            ([m["sel"]], "E-STOP", DANGER),
        ]),
        ("CONSOLE", [
            ([m["tri"]], "Toggle SI / imperial units", None),
            ([m["sq"]], f"Operator mark in log · hold to repeat every {MARK_REPEAT_S:g} s", None),
            ([m["cross"]], f"Hold {ZERO_HOLD_S:.0f} s to zero depth (averaged) · {ZERO_CLEAR_HOLD_S:.0f} s to clear", None),
        ]),
    ]
    return _map_body(sections, scale)


def keyboard_map_body(arm_hold_s, scale=1.0):
    """KEYBOARD / MOUSE list: the KEYBOARD tab of the console's Help > Controls Guide and the
    main menu's CONTROLS GUIDE card. Driving is controller-only;
    the keyboard has E-STOP and the dialog keys, and the rest is done with the mouse."""
    sections = [
        ("KEYBOARD", [
            (["SPACE"], "E-STOP: disarm and zero all thrusters", DANGER),
            (["LEFT", "RIGHT"], "Switch tabs in Controls Guide", None),
            (["ESC"], "Close Controls Guide, or cancel Reference Values", None),
            (["ENTER"], "OK in Controls Guide", None),
        ] + ([] if FROZEN else [      # the .exe has no terminal, so Ctrl+C only applies to "py rov_console.py"
            (["CTRL", "C"], "In the terminal: disarm, send zero thrust and exit", None),
        ])),
        ("MOUSE (ON-SCREEN BUTTONS)", [
            (["ARM"], f"Hold {arm_hold_s:.0f} s to arm · click to disarm", None),
            (["E-STOP"], "E-STOP", DANGER),
            (["REC"], "Click to start / stop recording the camera", None),
            (["ZERO"], f"Hold {ZERO_HOLD_S:.0f} s to zero depth (averaged) · click REL to clear", None),
            (["SI", "IMP"], "Click a telemetry card's chip to switch its units", None),
            (["DUALSHOCK 3", "XBOX"], "Which button names the console shows", None),
        ]),
    ]
    return _map_body(sections, scale, chip_w=152)    # wider key column for DUALSHOCK 3 + XBOX


def _map_body(sections, scale, chip_w=124):
    """Section heading + rows of [key chips]  description, as used by the maps above."""
    z = lambda v: round(v * scale)
    body = QWidget()
    bv = QVBoxLayout(body)
    bv.setContentsMargins(0, 0, 0, 0)
    bv.setSpacing(0)
    for i, (name, rows) in enumerate(sections):
        head_lbl = lab(name, z(9), MUTED)
        head_lbl.setContentsMargins(0, 10 if i == 0 else 16, 0, 6)
        bv.addWidget(head_lbl)
        for keys, text, color in rows:
            r = QHBoxLayout()
            r.setSpacing(4)
            chips = QWidget()
            chips.setFixedWidth(z(chip_w))
            ch = QHBoxLayout(chips)
            ch.setContentsMargins(0, 0, 0, 0)
            ch.setSpacing(4)
            for k in keys:
                ch.addWidget(key_chip(k, px=z(11)))
            ch.addStretch(1)
            r.addWidget(chips)
            r.addWidget(lab(text, z(11), color or "#c9d3de"), 1)
            bv.addLayout(r)
            bv.addSpacing(7)
    return body


MAP_TABS = (("ds3", "DUALSHOCK 3"), ("xbox", "XBOX"), ("keyboard", "KEYBOARD"))


def map_tabs(arm_hold_s, scale=1.0, margins=(16, 4, 16, 18)):
    """DUALSHOCK 3 / XBOX / KEYBOARD tabs, one map each. Shared by the main menu's CONTROLS
    GUIDE card and the console's Help > Controls Guide. The tab bar takes no focus, so the
    window's Left / Right keys can switch tabs (map_tab_step)."""
    z = lambda v: round(v * scale)
    tabs = QTabWidget()
    tabs.setDocumentMode(True)
    tabs.tabBar().setDrawBase(False)
    tabs.tabBar().setFont(mono(z(11), QFont.Weight.DemiBold))
    tabs.tabBar().setFocusPolicy(Qt.FocusPolicy.NoFocus)
    tabs.setStyleSheet(                                            # same tabs as VIEW LOGS
        f"QTabWidget::pane {{ border: none; background: {PANEL}; }}"
        f"QTabBar::tab {{ background: {PANEL}; color: {LABEL}; padding: {z(8)}px {z(14)}px;"
        f" font-family: {', '.join(repr(f) if ' ' in f else f for f in MONO)}; font-size: {z(11)}px; font-weight: 600;"
        f" border: none; border-bottom: 2px solid transparent; }}"
        f"QTabBar::tab:selected {{ color: {BRIGHT}; border-bottom: 2px solid {ACCENT}; }}"
        f"QTabBar::tab:hover {{ color: {BRIGHT}; }}")
    for kind, name in MAP_TABS:
        page = QFrame()
        page.setObjectName("mapPage")
        page.setStyleSheet(f"QFrame#mapPage {{ background: {PANEL}; }}")
        pv = QVBoxLayout(page)
        pv.setContentsMargins(*margins)
        pv.setSpacing(0)
        pv.addWidget(keyboard_map_body(arm_hold_s, scale) if kind == "keyboard"
                     else controller_map_body(kind, arm_hold_s, scale))
        pv.addStretch(1)
        tabs.addTab(page, name)
    return tabs


def map_tab_show(tabs, kind):
    """Show one tab: "ds3", "xbox" or "keyboard" (anything else: the layout in use)."""
    kinds = [k for k, _ in MAP_TABS]
    kind = kind if kind in kinds else LAYOUT["kind"]
    tabs.setCurrentIndex(kinds.index(kind) if kind in kinds else 0)


def map_tab_step(tabs, d):
    """Left / Right: previous / next tab (wraps)."""
    tabs.setCurrentIndex((tabs.currentIndex() + d) % tabs.count())


def map_tabs_hint(foot_lay, px, soft=TEXT, label=LABEL):
    """Footer hint: LEFT / RIGHT switch tabs · ESC to close."""
    foot_lay.addWidget(lab("LEFT / RIGHT", px, soft))
    foot_lay.addWidget(lab("switch tabs ·", px, label))
    foot_lay.addWidget(lab("ESC", px, soft))
    foot_lay.addWidget(lab("to close", px, label))


class ControllerMapDialog(QDialog):
    """Console Help > Controls Guide: the DUALSHOCK 3 / XBOX / KEYBOARD tabs (same as the main
    menu's CONTROLS GUIDE card). Opens on `kind`, or on the layout in use when kind is None.
    Left / Right switch tabs; Esc, the close button or OK closes it."""

    def __init__(self, parent, kind, arm_hold_s, scale=1.0):
        super().__init__(parent)
        z = lambda v: round(v * scale)
        self.setWindowTitle("Controls Guide")
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet(f"QDialog {{ background: {PANEL}; border: 1px solid {BORDER2}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # title bar
        head = QFrame()
        head.setObjectName("mapHead")
        head.setStyleSheet(f"QFrame#mapHead {{ background: {HEAD}; border-bottom: 1px solid {BORDER}; }}")
        hh = QHBoxLayout(head)
        hh.setContentsMargins(14, 8, 8, 8)
        hh.addWidget(lab("Controls Guide", z(13), "#c9d3de", QFont.Weight.Bold), 1)
        x = QPushButton("✕")
        x.setFixedSize(z(22), z(22))
        x.setFont(mono(z(12)))
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        x.setStyleSheet(f"QPushButton {{ border: none; border-radius: 2px; color: {LABEL}; background: transparent; }}"
                        f"QPushButton:hover {{ background: {BORDER}; color: {BRIGHT}; }}")
        x.clicked.connect(self.accept)
        hh.addWidget(x)
        root.addWidget(head)

        # body: the three tabs
        self.tabs = map_tabs(arm_hold_s, scale, margins=(14, 4, 14, 4))
        map_tab_show(self.tabs, kind)
        root.addWidget(self.tabs)

        # footer
        foot = QFrame()
        foot.setObjectName("mapFoot")
        foot.setStyleSheet(f"QFrame#mapFoot {{ background: #0a0e13; border-top: 1px solid {BORDER}; }}")
        fh = QHBoxLayout(foot)
        fh.setContentsMargins(14, 10, 14, 10)
        map_tabs_hint(fh, z(10))
        fh.addStretch(1)
        ok = QPushButton("OK")
        ok.setFixedWidth(z(72))
        ok.setFont(mono(z(11), QFont.Weight.DemiBold))
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setDefault(True)
        ok.setStyleSheet(f"QPushButton {{ padding: 6px 0; border: 1px solid {GRID}; border-radius: 3px;"
                         f" background: #1a2029; color: {BRIGHT}; }}"
                         f"QPushButton:hover {{ border-color: {ACCENT}; color: {ACCENT}; }}")
        ok.clicked.connect(self.accept)
        fh.addWidget(ok)
        root.addSpacing(14)
        root.addWidget(foot)
        # Widen to fit the longest line in the installed font (no wrapping, nothing cut off).
        self.setFixedWidth(max(z(440), self.sizeHint().width() + z(8)))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            map_tab_step(self.tabs, -1 if e.key() == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(e)     # Esc closes, Enter presses OK

    def showEvent(self, e):
        super().showEvent(e)
        p = self.parentWidget()
        if p is not None:   # centre over the console window
            g = p.frameGeometry()
            self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)