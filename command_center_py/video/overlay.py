"""Sensor-readings box drawn over recorded video: VIEW RECORDINGS player, SAVE FRAME and the
"MP4 video with readings" export all use draw_readings(), so they look the same.

The readings are the DATA rows the console logs every TELEM_LOG_S (config.py) while
recording; video/recordings.py readings_for() returns them as [(video seconds, row)].
"""

import bisect

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter

from command_center_py.ui.theme import BRIGHT, LABEL, mono

STALE_S = 3.0        # a reading older than this (link was down) shows as --
# Text size as a share of the picture height. Exports are usually watched stretched to fill a
# window or screen, so their box is drawn smaller than in the VIEW RECORDINGS player.
VIEW_TEXT = 0.022    # VIEW RECORDINGS player
EXPORT_TEXT = 0.020  # SAVE FRAME... and "Video with readings box" export
BOX_BG = QColor(0, 0, 0, 150)          # semi-transparent black: readable on bright and dark water
LABEL_C = QColor(LABEL)                # same colours as the console's labels and values
VALUE_C = QColor(BRIGHT)


def reading_at(readings, times, pos):
    """The latest reading at or before pos (video seconds), {} if it is over STALE_S old
    or there is none yet. times = [t for t, _ in readings], for bisect."""
    i = bisect.bisect_right(times, pos) - 1
    return readings[i][1] if i >= 0 and pos - times[i] <= STALE_S else {}


def fmt(v, spec):
    """format() without "-0.0": a value that rounds to zero shows as 0.0."""
    if v is None:
        return "--"
    s = format(v, spec)
    try:
        if float(s) == 0:
            s = format(0.0, spec)
    except ValueError:
        pass
    return s


def lines(r):
    """[(label, value)] for the box. r: a reading row ({} = no reading: values --)."""
    g = r.get
    val = lambda k, spec, unit: "--" if g(k) is None else f"{fmt(g(k), spec)}{unit}"   # no unit on --
    hdg = "--" if g("heading_deg") is None else f"{fmt(g('heading_deg'), '03.0f')}° {g('heading_cardinal') or ''}".strip()
    return [("DEPTH", val("depth_m", ".2f", " m")),          # 2 decimals, as on the console
            ("PRESSURE", val("pressure_kpa", ".1f", " kPa")),
            ("WATER", val("water_temp_c", ".1f", " °C")),
            ("INTERNAL", val("internal_temp_c", ".1f", " °C")),
            ("HEADING", hdg),
            ("ROLL", val("roll_deg", "+.1f", "°")),
            ("PITCH", val("pitch_deg", "+.1f", "°")),
            ("BATTERY", val("battery_v", ".2f", " V")),
            ("CAM TILT", val("camera_tilt_deg", "+.0f", "°")),
            ("THRUST GAIN", val("gain_pct", ".0f", " %"))]             # thrust gain; -- in logs before v2.3.0


def text(r):
    """The same readings as two lines of text (the readout under the player)."""
    v = dict(lines(r))
    return (f"DEPTH {v['DEPTH']}  ·  PRESSURE {v['PRESSURE']}  ·  WATER {v['WATER']}  ·  INTERNAL {v['INTERNAL']}\n"
            f"HEADING {v['HEADING']}  ·  ROLL {v['ROLL']}  ·  PITCH {v['PITCH']}  ·  BATTERY {v['BATTERY']}"
            f"  ·  CAM TILT {v['CAM TILT']}  ·  THRUST GAIN {v['THRUST GAIN']}")


def draw_readings(p, rect, r, text=VIEW_TEXT):
    """Paints the readings box in the top-left corner of rect (the picture's area, in p's
    coordinates). Sized from the picture's height: text = text size as a share of it
    (VIEW_TEXT in the player, EXPORT_TEXT in saved frames and exported video)."""
    rect = QRectF(rect)
    px = max(9.0, rect.height() * text)
    font = mono(round(px))                               # the console's monospace font
    fm = QFontMetricsF(font)
    rows = lines(r)
    lab_w = max(fm.horizontalAdvance(a) for a, _ in rows)
    val_w = max(fm.horizontalAdvance(b) for _, b in rows)
    gap, pad, lh = px * 0.9, px * 0.6, fm.height() * 1.05
    margin = rect.height() * 0.025
    box = QRectF(rect.left() + margin, rect.top() + margin, pad * 2 + lab_w + gap + val_w, pad * 2 + lh * len(rows))
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(BOX_BG)
    p.drawRoundedRect(box, px * 0.4, px * 0.4)
    p.setFont(font)
    y = box.top() + pad
    for a, b in rows:
        p.setPen(LABEL_C)
        p.drawText(QRectF(box.left() + pad, y, lab_w, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, a)
        p.setPen(VALUE_C)
        p.drawText(QRectF(box.left() + pad + lab_w + gap, y, val_w, lh), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, b)
        y += lh
    p.restore()
