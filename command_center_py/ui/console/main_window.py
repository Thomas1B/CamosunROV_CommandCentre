"""Main console window: layout, arming, failsafes, event log and control loop.

Opened from the main menu with a live Link (or DemoLink). Closing it returns to the
main menu - but only once the thrusters are disarmed.
"""

import html
import math
import os
import time
from pathlib import Path
from datetime import datetime, timezone

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QMainWindow,
                               QPushButton, QScrollArea, QTextEdit, QVBoxLayout,
                               QWidget)

from command_center_py.config import (APP_VERSION, RATE_HZ, GAIN_STEPS, DEFAULT_GAIN_INDEX, TILT_MIN,
                        TILT_MAX, TILT_STEP, ARM_HOLD_S, ZERO_HOLD_S, ZERO_CLEAR_HOLD_S, MARK_REPEAT_S, REQUIRE_LINK_TO_ARM,
                        RECOVER_PULSE_S, RECOVER_TIMEOUT_S,
                        THRUSTERS, LOSS_PRINT_S, VIDEO_PORT, VIDEO_STALE_S, AUTO_RECORD, DEMO_SIM_PAD, RECORDINGS_DIR,
                        TELEM_LOG_S,
                        INTERNAL_TEMP_WARN_C, INTERNAL_TEMP_CLEAR_C, BATT_EMPTY_V, BATT_FULL_V)
from command_center_py.logs import filenames
from command_center_py.controller.profiles import NONE as cp_NONE, CalibratedPad, load_all as cp_load_all
from command_center_py.vehicle.link import DemoLink
from command_center_py.controller.demo_pad import DemoPad
from command_center_py.logs.event_log import DATA_TAG, EventLogFile
from command_center_py.ui.console.exit_log_dialog import ExitLogDialog
from command_center_py.ui.console.exit_recording_dialog import ExitRecordingDialog
from command_center_py.vehicle.mixer import mix
from command_center_py.video.receiver import VideoReceiver
from command_center_py.ui.theme import (BG, PANEL, HEAD, BORDER, BORDER2, TEXT, BRIGHT, MUTED, DIM,
                          LABEL, ACCENT, WARN, DANGER, BLUE, SANS, VALUE_PX, UNIT_PX, fs, mono, lab)
from command_center_py.ui.console.reference_dialog import ReferenceDialog
from command_center_py.ui.widgets import (BipolarBar, TriggerBar, StickView, VideoPane, LevelBarSOC,
                            SectionHeader, ThrusterRow, Chip, MetricCard, StatusRow,
                            ControllerMapDialog, CONTROLLER_MAPS, LAYOUT)


CARDINALS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
             "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

# Telemetry "stm32_reset" (why the STM32 last restarted, from its RCC reset flags; must match
# RESET_CAUSE_NAMES in the Pi's rov/UART_DMA.py) -> (event-log text, status-row colour).
# WATCHDOG is the only one worth attention: the STM32 firmware hung for ~0.5 s and its
# IWDG restarted it. The others are expected (power-up, button / debugger).
STM32_RESET_TEXT = {
    "POWER_ON": ("power-on / brown-out", ACCENT),
    "WATCHDOG": ("the STM32 firmware hung for ~0.5 s (IWDG)", WARN),
    "PIN": ("reset pin (button or debugger)", ACCENT),
    "SOFTWARE": ("software reset", ACCENT),
    "OTHER": ("other (WWDG / low-power reset)", WARN),
}


class _FrameSignal(QObject):
    """Carries 'new camera frame' from the video receive thread to the GUI thread."""
    ready = Signal()


class ConsoleWindow(QMainWindow):
    closed = Signal()        # emitted once the console has shut down (back to the main menu)

    def __init__(self, link, pad, demo=False, vehicle=""):
        """link: an open Link / DemoLink (the console closes it on exit).
        pad: the shared Gamepad (owned by the app, not closed here), usually wrapped in a
        CalibratedPad that applies the controller profile picked in CONNECT VEHICLE."""
        super().__init__()
        # Never run demo mode on a real link: the simulated controller would arm and drive the ROV.
        demo = bool(demo) and isinstance(link, DemoLink)
        self.setWindowTitle("Camosun ROV — Control Console"
                            + (" — DEMO" + (f" · {vehicle}" if vehicle and vehicle != "DEMO" else "") if demo
                               else (f" — {vehicle}" if vehicle else "")))
        self.resize(1440, 900)
        self.setMinimumSize(1200, 760)

        self.demo = demo
        self.vehicle = vehicle
        self.link = link
        # demo mode: a simulated controller drives the vehicle until a real one is plugged in
        # (no controller plugged in: it stands in for the controller type of the chosen profile)
        sim_type = None
        if isinstance(pad, CalibratedPad) and pad.choice != cp_NONE:
            prof = next((p for p in cp_load_all() if p.name == pad.choice), None)
            sim_type = prof.controller if prof is not None and prof.controller else None
        sim_name = f"Simulated {sim_type} controller (demo)" if sim_type else "Simulated controller (demo)"
        self.pad = DemoPad(pad, lambda: self.armed, sim_name) if (demo and DEMO_SIM_PAD) else pad
        self.cal_pad = pad if isinstance(pad, CalibratedPad) else None   # controller profile in use
        self._force_close = False
        self._done = False
        self.notice = ""
        self.notice_until = 0.0
        self.kind = None               # "ds3" or "xbox" - picked with the toggle above STICK INPUT
        self.k = CONTROLLER_MAPS["ds3"]  # button names for the current layout

        self.armed = False
        self.tilt = 0
        self.gain_idx = DEFAULT_GAIN_INDEX
        self.throttles = [0] * 6
        self.tel = {}
        self.prev_buttons = {}
        self.arm_hold_start = None
        self.btn_hold_start = None           # on-screen ARM button held (hold ARM_HOLD_S to arm)
        self.tare = None                 # depth (m) taken as zero, or None = true depth (display only)
        self.zero_hold_start = None          # zeroing hold in progress (monotonic start time)
        self.zero_hold_src = None            # "pad" or "button" - which one has to stay held
        self.zero_samples = []               # depth readings recorded during the hold
        self.clear_hold_start = None         # CROSS / A hold to clear the zero
        self.repeat_at = {}
        self.was_connected = False
        self.was_linked = False
        self.next_reading = 0.0              # monotonic time of the next DATA row (TELEM_LOG_S)
        self.temp_warned = False
        self.leak_alarmed = False
        self.temp_warned = False
        self.leak_alarmed = False
        self._tilt_lock_logged = False       # "tilt locked" logged once per leak
        self.stm32_reset_seen = None         # stm32_reset already logged for this STM32 connection
        self.recover_until = 0.0           # send the recover bit until this time
        self.recover_deadline = None         # waiting for the leak shutdown to clear (or None)
        # Every event-log line is also saved to logs/<vehicle>_<start time>.csv (logs/event_log.py)
        # demo: <vehicle name>-DEMO_<time>.csv (DEMO_<time>.csv when no name), so demo logs stand out
        # DEMO MODE: nothing is saved (save=False) - the log is on screen only, and leaving demo
        # mode goes straight back to the main menu with no Session Log window
        self.log_file = EventLogFile((f"{vehicle}-DEMO" if vehicle and vehicle != "DEMO" else "DEMO") if demo else vehicle,
                                     save=not demo)

        self._build_ui()
        # Button labels: the controller profile's BUTTON LABELS choice if it has one, else the
        # toggle's last setting. The toggle above STICK INPUT can still change it.
        profile_kind = self.cal_pad.layout() if self.cal_pad is not None else None
        if profile_kind:
            LAYOUT["kind"] = profile_kind
        self._apply_kind(LAYOUT["kind"])

        # Live camera (not in demo mode - there is no camera to listen to).
        self.video_rx = None
        self._video_id = 0
        self._video_last_new = 0.0
        self._video_was_live = False
        self._auto_rec_done = False          # AUTO_RECORD: True once it has started REC this session
        if demo:
            self.video.set_video(None, False, "demo mode - no camera")
        else:
            self.video_rx = VideoReceiver(getattr(link, "video_port", VIDEO_PORT))
            # Low latency: frames are scaled to the video area in the receive thread, and each
            # one is drawn as soon as it is decoded (queued signal) - not on the next UI tick.
            self._frame_signal = _FrameSignal()
            self._frame_signal.ready.connect(self._on_new_frame)
            self.video_rx.on_frame = self._frame_signal.ready.emit
            self.video.on_view_size = self.video_rx.set_view_size
            self.video._view = None
            self.video._report_view()
        self.log("SYS", f"Console v{APP_VERSION} started" + ((" in DEMO mode" + (f" — {self.vehicle}" if self.vehicle and self.vehicle != "DEMO" else "")) if self.demo
                                                             else f" — {self.vehicle} @ {self.link.label}"), BLUE)
        if self.log_file.error:
            self.log("WARN", self.log_file.error, WARN)
        elif self.demo:
            self.log("LOG", "DEMO MODE — event log not saved", MUTED)
        else:
            self.log("LOG", f"Saving event log to {self.log_file.path.parent.name}/{self.log_file.path.name}", MUTED)
        self.log("CFG", f"Reference values — {self.link.refs.summary()}", ACCENT)
        self._refs_ack_logged = False
        if self.pad.error:
            self.log("WARN", self.pad.error, WARN)
        if self.link.error:
            self.log("WARN", self.link.error, WARN)

        # SPACE = E-STOP is the ONLY keyboard input that acts on the vehicle. Everything else that
        # controls or sends anything to the ROV is controller or mouse only - don't add key shortcuts.
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=lambda: self.estop("keyboard SPACE"))

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(int(1000 / RATE_HZ))
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self.refresh_ui)
        self.ui_timer.start(33)          # ~30 Hz is plenty for the display
        self.loss_timer = QTimer(self)
        self.loss_timer.timeout.connect(self.print_lost_packets)
        self.loss_timer.start(LOSS_PRINT_S * 1000)

    # ---------------- UI construction ----------------
    def _build_ui(self):
        self.setStyleSheet(f"""
            QMainWindow, QWidget#central {{ background: {BG}; }}
            QMenuBar {{ background: #141a22; color: {DIM}; border-bottom: 1px solid {BORDER}; padding: 2px 4px; }}
            QMenuBar::item {{ padding: 3px 9px; border-radius: 3px; background: transparent; }}
            QMenuBar::item:selected {{ background: {BORDER}; color: {BRIGHT}; }}
            QMenu {{ background: {HEAD}; color: {TEXT}; border: 1px solid {BORDER2}; }}
            QMenu::item {{ padding: 5px 18px; }}
            QMenu::item:selected {{ background: {BORDER}; }}
            QStatusBar {{ background: #10151c; border-top: 1px solid {BORDER}; color: {MUTED}; }}
            QStatusBar::item {{ border: none; }}
            QScrollArea {{ border: none; background: transparent; }}
            QScrollBar:vertical {{ background: {PANEL}; width: 8px; }}
            QScrollBar::handle:vertical {{ background: {BORDER2}; border-radius: 4px; }}
            QToolTip {{ background: {HEAD}; color: {TEXT}; border: 1px solid {BORDER2}; }}
        """)
        f = QFont()
        f.setFamilies(SANS)
        f.setPixelSize(fs(13))
        self.setFont(f)

        self._build_menu()

        central = QWidget()
        central.setObjectName("central")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_toolbar())

        body = QHBoxLayout()
        body.setSpacing(0)
        body.addWidget(self._build_left())
        body.addWidget(self._build_center(), 1)
        body.addWidget(self._build_right())
        root.addLayout(body, 1)
        self.setCentralWidget(central)
        self._build_statusbar()

    def _build_menu(self):
        mb = self.menuBar()
        title = lab("SUBSEA ROV CONSOLE", fs(11), ACCENT, QFont.Weight.Bold)
        title.setContentsMargins(8, 0, 12, 0)
        mb.setCornerWidget(title, Qt.Corner.TopLeftCorner)
        m = mb.addMenu("File")
        m.addAction("Reference Values…", self.show_reference_values)
        m.addAction("Back to Main Menu", self.close)
        m = mb.addMenu("Vehicle")
        a = QAction("Arm / Disarm", self)
        a.triggered.connect(self.toggle_arm_click)
        m.addAction(a)
        a = QAction("E-STOP\tSpace", self)
        a.triggered.connect(lambda: self.estop("menu"))
        m.addAction(a)
        if hasattr(self.link, "toggle_leak"):  # demo only: make the simulated leak sensor wet / dry
            m = mb.addMenu("Demo")
            m.addAction("Reset Demo", self._demo_reset)
            m.addAction("Toggle Simulated Leak", self._demo_toggle_leak)
        m = mb.addMenu("Help")
        m.addAction("Controls Guide", self.show_controller_map)      # DUALSHOCK 3 / XBOX / KEYBOARD tabs

    def _build_toolbar(self):
        bar = QFrame()
        bar.setFixedHeight(60)               # 44 + 8 px of extra space above and below the pills
        bar.setStyleSheet(f"QFrame#tb {{ background: #10151c; border-bottom: 1px solid {BORDER}; }}")
        bar.setObjectName("tb")
        h = QHBoxLayout(bar)
        h.setContentsMargins(12, 8, 12, 8)   # 8 px space above and below the pills
        h.setSpacing(10)

        pill_css = f"QFrame#pill {{ border: 1px solid {BORDER2}; border-radius: 4px; background: {HEAD}; }}"
        link = QFrame()
        link.setObjectName("pill")
        link.setStyleSheet(pill_css)
        lh = QHBoxLayout(link)
        lh.setContentsMargins(11, 5, 11, 5)
        lh.setSpacing(8)
        self.link_dot = QLabel()
        self.link_dot.setFixedSize(8, 8)
        lh.addWidget(self.link_dot)
        self.link_lbl = lab("LINK DOWN", fs(11), TEXT, QFont.Weight.DemiBold)
        lh.addWidget(self.link_lbl)
        lh.addWidget(lab(self.link.label, fs(11), MUTED))
        h.addWidget(link)

        stats = QFrame()
        stats.setObjectName("pill")
        stats.setStyleSheet(pill_css)
        sh = QHBoxLayout(stats)
        sh.setContentsMargins(11, 5, 11, 5)
        self.stats_lbl = QLabel()
        self.stats_lbl.setFont(mono(fs(11)))
        sh.addWidget(self.stats_lbl)
        h.addWidget(stats)

        clock = QFrame()                     # local time, in its own pill
        clock.setObjectName("pill")
        clock.setStyleSheet(pill_css)
        ch = QHBoxLayout(clock)
        ch.setContentsMargins(11, 5, 11, 5)
        self.clock_lbl = QLabel()
        self.clock_lbl.setFont(mono(fs(11)))
        ch.addWidget(self.clock_lbl)
        h.addWidget(clock)

        h.addStretch(1)
        self.pad_lbl = QLabel()
        self.pad_lbl.setFont(mono(fs(11)))
        h.addWidget(self.pad_lbl)

        # REC: records the camera stream to recordings/<vehicle>_<start time>.mkv (see video/receiver.py)
        self.rec_btn = QPushButton("● REC")
        self.rec_btn.setFont(mono(fs(12), QFont.Weight.Bold))
        self.rec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rec_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rec_btn.setMinimumWidth(fs(150))
        self.rec_btn.clicked.connect(self.toggle_recording)
        h.addWidget(self.rec_btn)
        self._rec_style = None
        self._rec_logged = None               # path whose "started" line is in the log
        self._session_recs = []               # recordings made this session (exit: keep or delete)

        self.arm_btn = QPushButton("DISARMED")
        self.arm_btn.setFont(mono(fs(12), QFont.Weight.Bold))
        self.arm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.arm_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.arm_btn.setMinimumWidth(fs(150))
        self.arm_btn.pressed.connect(self._arm_pressed)     # hold to arm, tap to disarm
        self.arm_btn.released.connect(self._arm_released)
        h.addWidget(self.arm_btn)
        self._arm_style = None

        es = QPushButton("E-STOP")
        es.setFont(mono(fs(12), QFont.Weight.Bold))
        es.setCursor(Qt.CursorShape.PointingHandCursor)
        es.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        es.setStyleSheet("QPushButton { padding: 7px 18px; border-radius: 4px; border: 1px solid #7f2b2e;"
                         " background: qlineargradient(y1:0, y2:1, stop:0 #3a1416, stop:1 #2a0f11); color: #ff6b6e; }"
                         " QPushButton:hover { background: #57191c; color: #fff; }")
        es.clicked.connect(lambda: self.estop("console button"))
        h.addWidget(es)
        return bar

    def _panel(self, width, side):
        f = QFrame()
        f.setFixedWidth(width)
        f.setObjectName("panel")
        f.setStyleSheet(f"QFrame#panel {{ background: {PANEL}; border-{side}: 1px solid {BORDER}; }}")
        v = QVBoxLayout(f)
        # leave 1 px free on the bordered side, or section headers / the telemetry grid
        # (which paint their own backgrounds) cover the panel's vertical border
        v.setContentsMargins(1 if side == "left" else 0, 0, 1 if side == "right" else 0, 0)
        v.setSpacing(0)
        return f, v

    def _build_left(self):
        outer, ov = self._panel(fs(216), "right")      # narrow, so the video can be larger
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        v.addWidget(SectionHeader("THRUSTER OUTPUT", "TX → PI"))
        tw = QWidget()
        tv = QVBoxLayout(tw)
        tv.setContentsMargins(12, 10, 12, 8)
        tv.setSpacing(8)
        self.thr_rows = []
        for name, role, _, _ in THRUSTERS:
            r = ThrusterRow(name, role)
            self.thr_rows.append(r)
            tv.addWidget(r)
        gain = QHBoxLayout()
        gain.addWidget(lab("GAIN", fs(11), DIM))
        self.gain_lbl = lab(f"{GAIN_STEPS[DEFAULT_GAIN_INDEX]} %", fs(11), DIM, QFont.Weight.Bold)
        gain.addWidget(self.gain_lbl)
        gain.addStretch(1)
        self.gain_hint = lab("", fs(10), MUTED)
        gain.addWidget(self.gain_hint)
        tv.addLayout(gain)
        v.addWidget(tw)
        v.addWidget(self._hline()) 

        cw2 = QWidget()
        cv = QVBoxLayout(cw2)
        cv.setContentsMargins(12, 10, 12, 10)
        cv.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(lab("Camera Tilt", fs(11), DIM))
        top.addStretch(1)
        self.tilt_lbl = lab("+0°", fs(16), WARN, QFont.Weight.Bold)
        top.addWidget(self.tilt_lbl)
        cv.addLayout(top)
        self.tilt_bar = BipolarBar(10)
        cv.addWidget(self.tilt_bar)
        ends = QHBoxLayout()
        ends.addWidget(lab(f"DOWN {TILT_MIN}°", fs(9), MUTED))
        ends.addStretch(1)
        ends.addWidget(lab(f"UP +{TILT_MAX}°", fs(9), MUTED))
        cv.addLayout(ends)
        tilt_hint = lab(f"D-pad ↑↓ · {TILT_STEP}° per step · hold to repeat", fs(10), MUTED)
        tilt_hint.setWordWrap(True)              # two lines if the column is narrow
        cv.addWidget(tilt_hint)
        v.addWidget(cw2)

        # controller toggle: DUALSHOCK 3 | XBOX - changes the button labels only
        # (SDL reads both pads with the same layout, so driving is identical)
        v.addWidget(self._hline())        # divider between GAIN and CONTROLLER
        tgw = QWidget()
        th = QHBoxLayout(tgw)
        th.setContentsMargins(12, 10, 12, 10)
        th.setSpacing(0)
        th.addWidget(lab("CONTROLLER", fs(11), DIM))
        th.addStretch(1)
        self.layout_btns = {}
        for kind, text, side in (("ds3", "DUALSHOCK 3", "left"), ("xbox", "XBOX", "right")):
            b = QPushButton(text)
            b.setFont(mono(fs(10), QFont.Weight.DemiBold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # keep SPACE = E-STOP working
            b.setFixedHeight(fs(22))
            b.setProperty("side", side)
            b.clicked.connect(lambda _=False, k=kind: self.set_layout(k))
            self.layout_btns[kind] = b
            th.addWidget(b)
        v.addWidget(tgw)

        self.stick_hdr = SectionHeader("STICK INPUT", "DUALSHOCK 3", top_border=True)
        v.addWidget(self.stick_hdr)
        sw = QWidget()
        sg = QGridLayout(sw)
        sg.setContentsMargins(12, 10, 12, 10)
        sg.setHorizontalSpacing(12)
        sg.setVerticalSpacing(4)
        self.stick_l, self.stick_r = StickView(), StickView(x_only=True)
        sg.addWidget(self.stick_l, 0, 0, Qt.AlignmentFlag.AlignHCenter)
        sg.addWidget(self.stick_r, 0, 1, Qt.AlignmentFlag.AlignHCenter)
        sg.addWidget(lab("L · FWD/BACK/SIDE", fs(9), MUTED, align=Qt.AlignmentFlag.AlignHCenter), 1, 0)
        sg.addWidget(lab("R · ROTATE (YAW)", fs(9), MUTED, align=Qt.AlignmentFlag.AlignHCenter), 1, 1)
        v.addWidget(sw)

        trw = QWidget()
        tg = QGridLayout(trw)
        tg.setContentsMargins(12, 5, 12, 10)
        tg.setHorizontalSpacing(8)
        tg.setVerticalSpacing(4)
        self.l2_bar, self.r2_bar = TriggerBar(BLUE), TriggerBar(ACCENT)
        self.l2_lbl, self.r2_lbl = lab("", fs(9), MUTED), lab("", fs(9), MUTED)
        tg.addWidget(self.l2_lbl, 0, 0)
        tg.addWidget(self.r2_lbl, 0, 1)
        tg.addWidget(self.l2_bar, 1, 0)
        tg.addWidget(self.r2_bar, 1, 1)
        v.addWidget(trw)

        cw = QWidget()
        cg = QGridLayout(cw)
        cg.setContentsMargins(12, 0, 12, 12)
        cg.setSpacing(4)
        self.chips = {}
        chip_layout = ["cross", "circle", "square", "triangle", "l1", "r1", "l2", "r2",
                       "select", "start", "dpad"]
        for i, key in enumerate(chip_layout):
            c = Chip("")      # text set by _apply_kind() for the connected controller
            self.chips[key] = c
            cg.addWidget(c, i // 4, i % 4)
        v.addWidget(cw)

        

        v.addStretch(1)

        scroll.setWidget(inner)
        ov.addWidget(scroll)
        return outer

    def _build_center(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.video = VideoPane()
        v.addWidget(self.video, 1)

        logf = QFrame()
        logf.setFixedHeight(150)
        logf.setObjectName("logf")
        logf.setStyleSheet(f"QFrame#logf {{ background: {PANEL}; border-top: 1px solid {BORDER}; }}")
        lv = QVBoxLayout(logf)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        hdr = QFrame()
        hdr.setObjectName("loghdr")
        hdr.setStyleSheet(f"QFrame#loghdr {{ border-bottom: 1px solid {BORDER}; }}")
        hh = QHBoxLayout(hdr)
        hh.setContentsMargins(12, 6, 12, 6)
        hh.addWidget(lab("EVENT LOG", fs(10), LABEL, QFont.Weight.Bold))
        hh.addWidget(lab(f"· command stream {RATE_HZ} Hz", fs(10), MUTED))
        hh.addStretch(1)
        lv.addWidget(hdr)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(mono(fs(11)))
        self.log_view.document().setMaximumBlockCount(300)
        self.log_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.log_view.setStyleSheet(f"QTextEdit {{ background: {PANEL}; border: none; color: {DIM}; padding: 4px 8px; }}")
        lv.addWidget(self.log_view)
        v.addWidget(logf)
        return w

    def _build_right(self):
        outer, v = self._panel(fs(212), "left")       # narrow, so the video can be larger
        v.addWidget(SectionHeader("TELEMETRY", "RX ← PI"))
        grid = QFrame()
        grid.setObjectName("mgrid")
        grid.setStyleSheet(f"QFrame#mgrid {{ background: {BORDER}; }}")
        g = QGridLayout(grid)
        g.setContentsMargins(0, 0, 0, 1)
        g.setSpacing(1)
        self.metrics = {}
        for i, (key, name) in enumerate([("depth", "DEPTH"), ("pressure", "PRESSURE"),
                                         ("water", "WATER TEMP"), ("internal", "INTERNAL TEMP")]):
            card = MetricCard(name, self.refresh_units,
                              on_zero=(self._zero_btn_pressed, self._zero_btn_released) if key == "depth" else None)
            self.metrics[key] = card
            g.addWidget(card, i // 2, i % 2)
        v.addWidget(grid)
        v.addWidget(self._hline())

        imu = QWidget()
        iv = QVBoxLayout(imu)
        iv.setContentsMargins(12, 12, 12, 12)
        iv.setSpacing(8)
        iv.addWidget(lab("IMU ATTITUDE", fs(10), LABEL, QFont.Weight.Bold))

        # heading: same row layout as ROLL / PITCH / YAW ("HEADING ....... 214°  SW"), no bar,
        # with a divider underneath
        hrow = QHBoxLayout()
        hrow.setSpacing(20)
        hrow.addWidget(lab("HEADING", fs(11), DIM), 0, Qt.AlignmentFlag.AlignBaseline)
        hrow.addStretch(1)
        self.heading_lbl = lab("--", VALUE_PX, BRIGHT, QFont.Weight.Bold)
        hrow.addWidget(self.heading_lbl, 0, Qt.AlignmentFlag.AlignBaseline)
        self.cardinal_lbl = lab("", VALUE_PX, BRIGHT, QFont.Weight.Bold)
        hrow.addWidget(self.cardinal_lbl, 0, Qt.AlignmentFlag.AlignBaseline)
        iv.addLayout(hrow)
        iv.addWidget(self._hline())

        self.imu_rows = {}
        for key in ("ROLL", "PITCH", "YAW"):
            top = QHBoxLayout()
            top.addWidget(lab(key, fs(11), DIM), 0, Qt.AlignmentFlag.AlignBaseline)
            top.addStretch(1)
            val = lab("--", VALUE_PX, BRIGHT, QFont.Weight.Bold)
            top.addWidget(val, 0, Qt.AlignmentFlag.AlignBaseline)
            iv.addLayout(top)
            bar = BipolarBar(6, knob=False)
            iv.addWidget(bar)
            self.imu_rows[key] = (val, bar)
        v.addWidget(imu)
        v.addWidget(self._hline())

        pw = QWidget()
        pv = QVBoxLayout(pw)
        pv.setContentsMargins(12, 12, 12, 12)
        pv.setSpacing(6)
        pv.addWidget(lab("BATTERY", fs(9), MUTED))
        self.volt_lbl = QLabel("--")
        self.volt_lbl.setFont(mono(VALUE_PX, QFont.Weight.Bold))
        pv.addWidget(self.volt_lbl)
        self.soc_bar = LevelBarSOC()
        pv.addWidget(self.soc_bar)
        v.addWidget(pw)
        v.addWidget(self._hline())

        sw = QWidget()
        sv = QVBoxLayout(sw)
        sv.setContentsMargins(12, 12, 12, 12)
        sv.setSpacing(6)
        sv.addWidget(lab("SYSTEM STATUS", fs(10), LABEL, QFont.Weight.Bold))
        self.st_leak = StatusRow("Leak sensor")
        self.st_link = StatusRow("Telemetry link")
        self.st_pad = StatusRow("Controller")
        self.st_cmd = StatusRow("Command stream")
        self.st_reset = StatusRow("STM32 reset")
        for r in (self.st_leak, self.st_link, self.st_pad, self.st_cmd, self.st_reset):
            sv.addWidget(r)
        v.addWidget(sw)
        v.addStretch(1)
        return outer

    def _hline(self):
        f = QFrame()
        f.setFixedHeight(1)
        f.setObjectName("hline")
        f.setStyleSheet(f"QFrame#hline {{ background: {BORDER}; }}")
        return f

    def _build_statusbar(self):
        sb = self.statusBar()
        sb.setFixedHeight(fs(24))
        sb.setSizeGripEnabled(False)
        self.msg_lbl = lab("", fs(10), DIM)
        self.msg_lbl.setContentsMargins(10, 0, 0, 0)
        sb.addWidget(self.msg_lbl, 1)
        self.tx_lbl = lab("", fs(10), MUTED)
        self.rx_lbl = lab("", fs(10), MUTED)
        self.lost_lbl = lab("", fs(10), MUTED)      # command packets that never reached the Pi
        ver = lab(f"v{APP_VERSION}", fs(10), MUTED)
        ver.setContentsMargins(0, 0, 12, 0)          # keep the version off the window edge
        for w in (self.tx_lbl, self.rx_lbl, self.lost_lbl, ver):
            sb.addPermanentWidget(w)

    # ---------------- actions ----------------
    def log(self, tag, msg, color=ACCENT, snapshot=None, screen=True):
        """Adds a line to the on-screen EVENT LOG (local time) and saves it to the CSV log
        file (local + UTC time). snapshot: telemetry values for the file's columns (MARK, DATA).
        screen=False: file only (the 1 s DATA readings)."""
        when = datetime.now(timezone.utc)
        rx = getattr(self, "video_rx", None)
        if rx is not None and not (snapshot or {}).get("video_file"):
            rec = rx.recording()
            if rec["state"] == "rec":              # while recording, every event gets its video time
                snapshot = dict(snapshot or {}, video_time=self._rec_clock(rec["seconds"]),
                                video_file=os.path.basename(rec["path"]))
        err = self.log_file.error
        self.log_file.write(when, tag, msg, snapshot)
        t = when.astimezone().strftime("%H:%M:%S")
        if self.log_file.error and not err:          # writing just failed: say so once
            self.log_view.append(f'<span style="color:{WARN}">{html.escape(self.log_file.error)}</span>')
        if not screen:
            return
        tagp = html.escape(tag).ljust(5).replace(" ", "&nbsp;")
        self.log_view.append(f'<span style="color:#4d5d6d">{t}</span>&nbsp;&nbsp;'
                             f'<span style="color:{color}; font-weight:600">{tagp}</span>&nbsp;'
                             f'<span style="color:{DIM}">{html.escape(msg)}</span>')

    def _demo_reset(self):
        """Demo > Reset Demo: disarm and start the demo over in place - simulated vehicle back to its
        start (depth, heading, leak dry), simulated controller script from the beginning, and camera
        tilt, thrust gain, depth zero and units back to their defaults. The event log carries on."""
        self.disarm("demo reset", "DEMO", MUTED)      # logs only if it was armed
        self.throttles = [0] * 6
        self.arm_hold_start = self.btn_hold_start = None
        self.link.reset()
        if isinstance(self.pad, DemoPad):
            self.pad.reset()
        self.tilt = 0
        self.gain_idx = DEFAULT_GAIN_INDEX
        self.tare = None
        self.zero_hold_start, self.zero_hold_src, self.zero_samples = None, None, []
        self.clear_hold_start = None
        self.repeat_at = {}
        self.leak_alarmed = False
        self._tilt_lock_logged = False
        self.recover_until, self.recover_deadline = 0.0, None
        for c in self.metrics.values():
            c.set_imperial(False)
        self._update_metrics()
        self.log("DEMO", "Demo reset — simulated vehicle, controller script, tilt, gain, depth zero and units "
                         "back to the start", MUTED)

    def _demo_toggle_leak(self):
        wet = self.link.toggle_leak()
        self.log("DEMO", "Simulated leak sensor " + ("WET" if wet else "dry"), MUTED)

    def try_arm(self, source):
        now = time.monotonic()
        if self.leak_alarmed:                # leak shutdown: the arm hold asks the ROV to recover
            self.request_recover(now)
            return
        pad = self.pad.snapshot()
        if not pad.connected:                # arming needs a controller; disarming / E-STOP never do
            self.log("DENY", "Arm refused — no controller connected", WARN)
            return
        if max(abs(pad.lx), abs(pad.ly), abs(pad.rx), abs(pad.ry)) > 0.15:
            self.log("DENY", "Arm refused — centre both sticks first", WARN)
            return
        if max(pad.l2, pad.r2) > 0.15:
            self.log("DENY", f"Arm refused — release {self.k['l2']} and {self.k['r2']} first", WARN)
            return
        if REQUIRE_LINK_TO_ARM and not self.link.up(now):
            self.log("DENY", "Arm refused — no telemetry link to the Pi", WARN)
            return
        self.armed = True
        self.log("ARM", "Thrusters ARMED", ACCENT)

    # ---- leak recovery ---------------------------------------------------------------------
    # After a leak the console disarms (see _failsafes). Holding START / the ARM button for
    # ARM_HOLD_S then sends the recover bit for RECOVER_PULSE_S. The STM32 clears its leak
    # shutdown only if the sensor is dry; when telemetry shows it cleared, the console arms.
    # The STM32's telemetry "leak" is its latched shutdown flag, not the live sensor, so it
    # stays 1 until the recover is processed: the only sign of a wet sensor is the shutdown
    # still being set RECOVER_TIMEOUT_S after the request.

    def request_recover(self, now):
        if self.recover_deadline is not None:
            return                           # already waiting for an answer
        self.recover_until = now + RECOVER_PULSE_S
        self.recover_deadline = now + RECOVER_TIMEOUT_S
        self.log("RECOV", "Leak recovery requested — sending recover to the ROV", WARN)

    def _service_recover(self, now, leak):
        if self.recover_deadline is None:
            return
        if not leak:                         # STM32 cleared FAULT_LEAK -> arm as asked
            self.recover_deadline, self.recover_until = None, 0.0
            self.log("RECOV", "Leak shutdown cleared", ACCENT)
            self.try_arm("recover")
        elif now >= self.recover_deadline:
            self.recover_deadline, self.recover_until = None, 0.0
            self.log("DENY", "Recover refused — leak sensor still wet", DANGER)

    def disarm(self, reason, tag="ARM", color=MUTED):
        if self.armed:
            self.armed = False
            # the log says what happened, not where it came from; failsafe disarms keep their cause
            self.log(tag, "Thrusters disarmed" + ("" if tag == "ARM" else f" — {reason}"), color)
            if tag != "DEMO":                # not Demo > Reset Demo (which starts the script over)
                self._demo_hold()

    def _demo_hold(self):
        """Demo mode: after any disarm or E-STOP the simulated controller stays disarmed (it never
        re-arms by itself, see controller/demo_pad.py) - say how to carry on."""
        if isinstance(self.pad, DemoPad) and self.pad.has_armed and not self.pad.real.snapshot().connected:
            self.log("DEMO", f"Simulated controller stopped — hold ARM {ARM_HOLD_S:.0f} s to re-arm, "
                             "or Demo > Reset Demo", MUTED)

    def estop(self, source):
        was = self.armed
        self.armed = False
        self.arm_hold_start = None
        self.btn_hold_start = None
        self.throttles = [0] * 6
        self.link.send(False, self.throttles, self.tilt)   # send zero frame immediately
        self.log("ESTOP", "E-STOP" + ("" if was else " (already disarmed)"), DANGER)
        if was:
            self._demo_hold()

    def toggle_arm_click(self):
        """Vehicle ▸ Arm / Disarm: disarms; arming needs a 1 s hold (ARM button or START)."""
        if self.armed:
            self.disarm("menu")
        else:
            self.log("DENY", f"To arm, hold the ARM button or {self.k['start']} for {ARM_HOLD_S:.0f} s", WARN)

    def _arm_pressed(self):
        if self.armed:
            self.disarm("console button")
        else:
            self.btn_hold_start = time.monotonic()

    def _arm_released(self):
        self.btn_hold_start = None

    # ---- depth zero (tare) ----------------------------------------------------------------
    # Display only: the reference values, Pi and STM32 keep true depth, so auto depth control
    # and limits are unaffected. Cleared when this console window closes.
    # Zeroing: hold CROSS / A or the ZERO chip for ZERO_HOLD_S; every depth reading during the
    # hold is recorded and their average becomes the zero. Releasing early cancels.
    # Clearing: click REL, or hold CROSS / A for ZERO_CLEAR_HOLD_S.

    def start_zero(self, src, now):
        if self.tare is not None or self.zero_hold_start is not None:
            return
        self.zero_hold_start, self.zero_hold_src, self.zero_samples = now, src, []

    def cancel_zero(self, src):
        if self.zero_hold_start is None or self.zero_hold_src != src:
            return
        self.zero_hold_start, self.zero_hold_src, self.zero_samples = None, None, []
        self.log("DEPTH", f"Depth zero cancelled — released before {ZERO_HOLD_S:.0f} s", MUTED)

    def _service_zero(self, now):
        """Called every tick after telemetry: record depth while held, finish after ZERO_HOLD_S."""
        if self.zero_hold_start is None:
            return
        d = self._num("depth_m")
        if d is not None:
            self.zero_samples.append(d)
        if now - self.zero_hold_start < ZERO_HOLD_S:
            return
        samples = self.zero_samples
        self.zero_hold_start, self.zero_hold_src, self.zero_samples = None, None, []
        if not samples:
            self.log("DENY", "Can't zero depth — no depth readings during the hold", WARN)
            return
        self.tare = sum(samples) / len(samples)
        self.log("DEPTH", f"Depth zeroed at {self.tare:.2f} m — average of {len(samples)} readings "
                          f"over {ZERO_HOLD_S:.0f} s", WARN)
        self._update_metrics()

    def clear_zero(self, source):
        if self.tare is None:
            return
        self.tare = None
        self.log("DEPTH", "Depth zero cleared — showing true depth", MUTED)
        self._update_metrics()

    def _zero_btn_pressed(self):
        if self.tare is not None:
            self.clear_zero("console button")
        else:
            self.start_zero("button", time.monotonic())

    def _zero_btn_released(self):
        self.cancel_zero("button")

    def refresh_units(self):
        self._update_metrics()

    def set_layout(self, kind):
        """Toggle clicked: switch the button labels and remember it for the main menu."""
        if kind == self.kind:
            return
        LAYOUT["kind"] = kind
        self._apply_kind(kind)
        self.log("PAD", f"Button labels set to {self.k['short']}", ACCENT)

    def _apply_kind(self, kind):
        """Relabel every controller-specific label for a DualShock 3 ("ds3") or Xbox ("xbox") pad."""
        if kind == self.kind:
            return
        self.kind = kind
        k = self.k = CONTROLLER_MAPS[kind]
        for name, b in self.layout_btns.items():
            on = name == kind
            r = "border-top-left-radius: 3px; border-bottom-left-radius: 3px;" if b.property("side") == "left" \
                else "border-top-right-radius: 3px; border-bottom-right-radius: 3px; border-left: none;"
            if on:
                b.setStyleSheet(f"QPushButton {{ padding: 0 10px; border: 1px solid #2a6f5c; {r}"
                                f" background: #123a30; color: {ACCENT}; }}")
            else:
                b.setStyleSheet(f"QPushButton {{ padding: 0 10px; border: 1px solid {BORDER2}; {r}"
                                f" background: {HEAD}; color: #7c8b9c; }}"
                                f"QPushButton:hover {{ color: {BRIGHT}; }}")
        self.stick_hdr.right.setText(k["short"])
        self.gain_hint.setText(f"{k['l1']} ▼  {k['r1']} ▲")
        self.l2_lbl.setText(f"{k['l2']} · DESCEND")
        self.r2_lbl.setText(f"{k['r2']} · ASCEND")
        chip_text = {"cross": k["cross"], "circle": k["circle"], "square": k["sq"], "triangle": k["tri"],
                     "l1": k["l1"], "r1": k["r1"], "l2": k["l2"], "r2": k["r2"],
                     "select": k["sel"], "start": k["start"], "dpad": "↑↓"}
        for key, chip in self.chips.items():
            chip.setText(chip_text[key])

    def show_reference_values(self):
        """File > Reference Values...: edit the Bar30 reference values and send them to the Pi."""
        dlg = ReferenceDialog(self, self.link.refs, scale=fs(100) / 100)
        if dlg.exec() and dlg.result_refs is not None:
            if dlg.result_refs == self.link.refs:
                return
            self.link.set_refs(dlg.result_refs)
            self._refs_ack_logged = False
            self.log("CFG", f"Reference values — {dlg.result_refs.summary()} (sending to Pi)", ACCENT)

    def show_controller_map(self, kind=None):
        """Help > Controls Guide, on the tab for the layout in use (or `kind`)."""
        ControllerMapDialog(self, kind, ARM_HOLD_S, scale=fs(100) / 100).exec()

    # ---------------- control loop ----------------
    def tick(self):
        now = time.monotonic()
        pad = self.pad.snapshot()
        self._handle_pad(pad, now)
        if (self.btn_hold_start is not None and not self.armed
                and now - self.btn_hold_start >= ARM_HOLD_S):
            self.btn_hold_start = None
            self.try_arm("console button held")
        self.throttles = self._mix(pad) if (self.armed and pad.connected) else [0] * 6
        self.link.send(self.armed, self.throttles, self.tilt, recover=now < self.recover_until)
        self.link.service_refs(now)          # reference values -> Pi, resent until acknowledged
        tel = self.link.poll()
        if tel:
            self.tel.update(tel)
        self._service_zero(now)              # depth zero: record / average readings while held
        self._failsafes(now)
        self._log_reading(now)               # every TELEM_LOG_S: sensor readings -> session log (DATA)

    def print_lost_packets(self):
        """Every LOSS_PRINT_S seconds, print lost command packets (laptop -> Pi) to the terminal."""
        stamp = datetime.now().strftime("%H:%M:%S")
        counts = self.link.take_lost()
        if counts is None:
            print(f"[{stamp}] Packets lost: unknown - no ack/rx_cmds from the Pi yet", flush=True)
            return
        lost, sent = counts
        print(f"[{stamp}] {lost} packets lost in the past {LOSS_PRINT_S} seconds, {lost}/{sent}", flush=True)

    def refresh_ui(self):
        self._refresh(self.pad.snapshot(), time.monotonic())

    def _handle_pad(self, pad, now):
        if pad.connected and not self.was_connected:
            self.log("PAD", f"Controller connected — {pad.name} [{pad.mode}]", ACCENT)
            if self.cal_pad is not None and pad.name == self.cal_pad.base.snapshot().name:   # not the demo pad
                self.log("PAD", self.cal_pad.status(), ACCENT if self.cal_pad.profile else MUTED)
        if not pad.connected and self.was_connected:
            # Controller lost: disarm and, like E-STOP, send a zero-thrust frame straight away
            # rather than waiting for the next tick. The camera tilt stays where it is - the
            # D-pad is the only tilt input, so it can't change until the controller is back.
            self.log("PAD", "Controller disconnected", WARN)
            self.disarm("controller lost", "FAIL", WARN)
            self.btn_hold_start = None
            self.throttles = [0] * 6
            self.link.send(False, self.throttles, self.tilt)
            self.arm_hold_start = None
            self.cancel_zero("pad")
            self.clear_hold_start = None
        self.was_connected = pad.connected
        if not pad.connected:
            self.prev_buttons = {}
            return

        prev = self.prev_buttons
        pressed = lambda b: pad.down(b) and not prev.get(b)

        if pressed("select"):
            self.estop("controller " + self.k["sel"])

        if pressed("start"):
            if self.armed:
                self.disarm(self.k["start"])
            else:
                self.arm_hold_start = now
        if not pad.down("start"):
            self.arm_hold_start = None
        elif self.arm_hold_start is not None and not self.armed and now - self.arm_hold_start >= ARM_HOLD_S:
            self.arm_hold_start = None
            self.try_arm(f"{self.k['start']} held")

        # Camera tilt and thrust gain only work while ARMED. After an E-STOP or any other disarm
        # (START tap, controller lost, link lost, leak) they are locked until the pilot re-arms.
        # (The sticks need no lock: thrust is always zero while disarmed, see tick().)
        for b, d in (("up", 1), ("down", -1)):
            if pressed(b):
                self._step_tilt(d, first=True)
                self.repeat_at[b] = now + 0.40
            elif pad.down(b) and now >= self.repeat_at.get(b, math.inf):
                self._step_tilt(d)
                self.repeat_at[b] = now + 0.12

        # L1 / R1: one gain step on the press, then repeats while held (same timing as the D-pad)
        for b, d in (("l1", -1), ("r1", 1)):
            if pressed(b):
                self._step_gain(d, first=True)
                self.repeat_at[b] = now + 0.40
            elif pad.down(b) and now >= self.repeat_at.get(b, math.inf):
                self._step_gain(d)
                self.repeat_at[b] = now + 0.12
        if pressed("triangle"):
            imp = not all(c.imperial for c in self.metrics.values())
            for c in self.metrics.values():
                c.set_imperial(imp)
            self._update_metrics()
        # CROSS / A: hold ZERO_HOLD_S to zero depth (averaged), or ZERO_CLEAR_HOLD_S to clear it
        if pressed("cross"):
            if self.tare is None:
                self.start_zero("pad", now)
            else:
                self.clear_hold_start = now
        if not pad.down("cross"):
            self.cancel_zero("pad")
            self.clear_hold_start = None
        elif self.clear_hold_start is not None and now - self.clear_hold_start >= ZERO_CLEAR_HOLD_S:
            self.clear_hold_start = None
            self.clear_zero(f"{self.k['cross']} held")
        # SQUARE / X: one mark on the press, then one more every MARK_REPEAT_S while held
        if pressed("square"):
            self._log_mark()
            self.repeat_at["square"] = now + MARK_REPEAT_S
        elif pad.down("square") and now >= self.repeat_at.get("square", math.inf):
            self._log_mark()
            self.repeat_at["square"] = now + MARK_REPEAT_S

        self.prev_buttons = dict(pad.buttons)

    def _log_mark(self):
        """Operator mark: logs a snapshot of the telemetry at that moment, on screen and as
        separate columns in the CSV log file. Values that are not available show as "--"."""
        linked = self.link.up(time.monotonic())
        d, p, wt, it, roll, pitch, yaw_pm, hdg, card, v, rel, leak = self._readings(linked)

        r = lambda x, n: None if x is None else round(x, n) + 0.0      # + 0.0 turns -0.0 into 0.0
        f = lambda x, n, sign="": "--" if x is None else format(r(x, n), f"{sign}.{n}f")
        msg = (f"Operator mark — depth {f(d, 1)} m"
               + (f" (rel {f(rel, 1)} m)" if rel is not None else "")
               + f" · {f(p, 1)} kPa · water {f(wt, 1)} °C · internal {f(it, 1)} °C"
               + f" · roll {f(roll, 1, '+')}° pitch {f(pitch, 1, '+')}° yaw {f(yaw_pm, 1, '+')}°"
               + f" · heading {'--' if hdg is None else f'{hdg:03.0f}° {card}'}"
               + f" · battery {f(v, 2)} V · leak {leak}")
        rec = self.video_rx.recording() if self.video_rx is not None else {"state": "off"}
        vt = vfile = None
        if rec["state"] == "rec":               # where this mark is in the recording
            vt, vfile = self._rec_clock(rec["seconds"]), os.path.basename(rec["path"])
            msg += f" · REC {vt}"
        snapshot = dict(self._reading_snapshot(linked), video_time=vt, video_file=vfile)
        self.log("MARK", msg, BLUE, snapshot)

    def _readings(self, linked):
        """The telemetry values a MARK or DATA row saves, unrounded (None where not available):
        depth, pressure, water, internal, roll, pitch, yaw (-180..+180), heading (0..360),
        compass point, battery, relative depth, leak text."""
        num = lambda k: self._num(k) if linked else None
        d, p, wt, it = num("depth_m"), num("pressure_kpa"), num("water_c"), num("internal_c")
        roll, pitch, yaw, v = num("roll"), num("pitch"), num("yaw"), num("voltage")
        rel = None if (d is None or self.tare is None) else d - self.tare
        hdg = None if yaw is None else yaw % 360
        card = None if hdg is None else CARDINALS[int(round(hdg / 22.5)) % 16]
        yaw_pm = None if yaw is None else ((yaw + 180) % 360) - 180      # -180..+180, as the YAW bar
        leak_raw = self.tel.get("leak") if linked else None
        leak = "NO DATA" if leak_raw is None else ("LEAK" if leak_raw else "DRY")
        return d, p, wt, it, roll, pitch, yaw_pm, hdg, card, v, rel, leak

    def _reading_snapshot(self, linked):
        """_readings() as the log file's columns (SI units, rounded)."""
        d, p, wt, it, roll, pitch, yaw_pm, hdg, card, v, rel, leak = self._readings(linked)
        r = lambda x, n: None if x is None else round(x, n) + 0.0      # + 0.0 turns -0.0 into 0.0
        return {"depth_m": r(d, 2), "rel_depth_m": r(rel, 2), "pressure_kpa": r(p, 1),
                "water_temp_c": r(wt, 2), "internal_temp_c": r(it, 2),
                "roll_deg": r(roll, 2), "pitch_deg": r(pitch, 2), "yaw_deg": r(yaw_pm, 2),
                "heading_deg": r(hdg, 1), "heading_cardinal": card, "battery_v": r(v, 2),
                "camera_tilt_deg": self.tilt,   # commanded tilt (the servo has no position feedback)
                "gain_pct": GAIN_STEPS[self.gain_idx],   # thrust gain setting
                "leak": leak}

    def _log_reading(self, now):
        """Every TELEM_LOG_S while telemetry is coming in: one DATA row with the sensor
        readings, saved to the session log file only (not the on-screen EVENT LOG). log() adds
        the video time while REC is on. No telemetry (link down): no rows, so the gap shows it."""
        if now < self.next_reading or not self.link.up(now):
            return
        # next one TELEM_LOG_S after the last (no drift); after a gap (link down) start afresh
        nxt = self.next_reading + TELEM_LOG_S
        self.next_reading = nxt if nxt > now else now + TELEM_LOG_S
        self.log(DATA_TAG, "", snapshot=self._reading_snapshot(True), screen=False)

    def _step_gain(self, d, first=False):
        """One thrust-gain step down (d = -1, L1) or up (d = +1, R1). first: a fresh press (not a
        hold-repeat) - only those log a refusal. Stops at the lowest / highest step."""
        if not self.armed:                   # disarmed / E-STOP: gain is locked until re-armed
            if first:
                self.log("DENY", "Thrust gain locked — arm first", WARN)
            return
        new = max(0, min(len(GAIN_STEPS) - 1, self.gain_idx + d))
        if new != self.gain_idx:
            self.gain_idx = new
            self.log("CMD", f"Thrust gain {GAIN_STEPS[self.gain_idx]}%", ACCENT)

    def _step_tilt(self, d, first=False):
        """first: a fresh D-pad press (not a hold-repeat) - only those log a refusal."""
        if self.leak_alarmed:                # leak: camera tilt is locked at its current angle
            if not self._tilt_lock_logged:
                self._tilt_lock_logged = True
                self.log("DENY", "Camera tilt locked — leak detected", WARN)
            return
        if not self.armed:                   # disarmed / E-STOP: tilt is held until re-armed
            if first:
                self.log("DENY", "Camera tilt locked — arm first", WARN)
            return
        new = max(TILT_MIN, min(TILT_MAX, self.tilt + d * TILT_STEP))
        if new != self.tilt:
            self.tilt = new
            self.log("CAM", f"Camera tilt {new:+d}°", BLUE)

    def _mix(self, pad):
        return mix(pad, GAIN_STEPS[self.gain_idx], self._deadzones())

    def _deadzones(self):
        """Per-axis deadzones from the controller profile (None = config.py defaults)."""
        return self.cal_pad.deadzones() if self.cal_pad is not None else None

    def _failsafes(self, now):
        if self.link.refs_acked() and not self._refs_ack_logged:
            self._refs_ack_logged = True
            self.log("CFG", "Reference values applied by the Pi", ACCENT)
        elif not self.link.refs_acked() and self._refs_ack_logged:
            self._refs_ack_logged = False    # Pi restarted / lost them - they are being resent
        linked = self.link.up(now)
        if linked and not self.was_linked:
            self.log("LINK", "Telemetry received — link up", ACCENT)
        if not linked and self.was_linked:
            self.log("LINK", "Telemetry lost", DANGER)
            self.disarm("link lost", "FAIL", DANGER)
        self.was_linked = linked

        it = self.tel.get("internal_c")
        if isinstance(it, (int, float)):
            if it > INTERNAL_TEMP_WARN_C and not self.temp_warned:
                self.temp_warned = True
                self.log("WARN", f"Internal temp high — {it:.1f} °C", WARN)
            elif it < INTERNAL_TEMP_CLEAR_C:
                self.temp_warned = False
        # Leak: the live sensor ("leak") or the STM32's latched leak shutdown (FAULT_LEAK in
        # "faults", held until a recover command). On a new leak the console disarms the
        # thrusters (zero thrust frames from the next tick) and locks the camera tilt.
        faults = self.tel.get("faults") or []
        leak = bool(self.tel.get("leak")) or "LEAK" in faults   # STM32: latched shutdown flag
        if self.tel.get("stm32") is False:   # STM32 not answering: no leak data, keep the last state
            leak = self.leak_alarmed
        was_leak = self.leak_alarmed
        if leak and not self.leak_alarmed:
            self.log("ALARM", "LEAK DETECTED — surface the vehicle", DANGER)
            self.disarm("leak detected", "FAIL", DANGER)
        if not leak:
            self._tilt_lock_logged = False
        self.leak_alarmed = leak
        if not leak and was_leak and self.recover_deadline is None:   # cleared some other way
            self.log("RECOV", "Leak shutdown cleared", ACCENT)
        self._service_recover(now, leak)
        self._report_stm32_reset(linked)

    def _report_stm32_reset(self, linked):
        """Logs why the STM32 last restarted, once each time it (re)connects, like the Pi does.

        "stm32_reset" is information, not a fault: the STM32 is already running again when it
        is sent. It is null while the STM32 is not answering, so a restart (link to the STM32
        drops, then comes back) is logged again even if the cause is the same as before.
        """
        cause = self.tel.get("stm32_reset") if linked else None
        if not isinstance(cause, str) or self.tel.get("stm32") is False:
            self.stm32_reset_seen = None     # STM32 / link gone: log the cause again on return
            return
        if cause == self.stm32_reset_seen:
            return
        self.stm32_reset_seen = cause
        text, color = STM32_RESET_TEXT.get(cause, (f"unknown cause {cause}", WARN))
        if cause == "WATCHDOG":
            self.log("WARN", f"STM32 restarted by its watchdog — {text}", WARN)
        else:
            self.log("STM32", f"STM32 last reset: {text}", color)

    # ---------------- UI refresh ----------------
    def _num(self, key):
        v = self.tel.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def _update_metrics(self):
        d, p, wt, it = (self._num(k) for k in ("depth_m", "pressure_kpa", "water_c", "internal_c"))
        f = lambda v, fmt: "--" if v is None else format(v, fmt)
        c2f = lambda c: None if c is None else c * 9 / 5 + 32
        dc = self.metrics["depth"]
        rd = None if d is None else (d - self.tare if self.tare is not None else d)   # zeroed depth
        rd = None if rd is None else round(rd, 2) + 0.0   # 2 decimals (1 cm); + 0.0: no "-0.00"
        dc.set(f(rd, ".2f"), "m", f(None if rd is None else round(rd * 3.28084, 2) + 0.0, ".2f"), "ft")
        self.metrics["pressure"].set(f(p, ".1f"), "kPa", f(None if p is None else p * 0.145038, ".1f"), "psi")
        self.metrics["water"].set(f(wt, ".1f"), "°C", f(c2f(wt), ".1f"), "°F")
        self.metrics["internal"].set(f(it, ".1f"), "°C", f(c2f(it), ".1f"), "°F",
                                     WARN if (it is not None and it > INTERNAL_TEMP_WARN_C) else BRIGHT)

    def _refresh(self, pad, now):
        linked = self.link.up(now)

        # toolbar
        lc = ACCENT if linked else "#e5484d"
        if lc != getattr(self, "_link_dot_col", None):       # restyle only when it changes
            self._link_dot_col = lc
            self.link_dot.setStyleSheet(f"background: {lc}; border-radius: 4px;")
        self.link_lbl.setText("LINK UP" if linked else "LINK DOWN")
        rtt = "--" if self.link.rtt_ms is None or not linked else f"{self.link.rtt_ms:.1f}"
        loss = "--" if self.link.loss_pct is None or not linked else f"{self.link.loss_pct:.1f}"
        sep = f'<span style="color:{BORDER2}">&nbsp;│&nbsp;</span>'
        self.stats_lbl.setText(
            f'<span style="color:{MUTED}">RATE </span><b style="color:{TEXT}">{RATE_HZ}</b><span style="color:{MUTED}"> Hz</span>{sep}'
            f'<span style="color:{MUTED}">RTT </span><b style="color:{TEXT}">{rtt}</b><span style="color:{MUTED}"> ms</span>{sep}'
            f'<span style="color:{MUTED}">LOSS </span><b style="color:{TEXT}">{loss}</b><span style="color:{MUTED}"> %</span>')
        self.clock_lbl.setText(f'<b style="color:#7fd9c0">{datetime.now().strftime("%H:%M:%S")}</b>'
                               f'<span style="color:{MUTED}"> LOCAL</span>')
        if pad.connected:
            # Show the configured layout, not the driver's device name (DsHidMini can make
            # a DualShock 3 report itself as an Xbox pad). The real name is in the event log.
            self.pad_lbl.setText(f'<span style="color:#7c8b9c">GAMEPAD </span>'
                                 f'<b style="color:{ACCENT}">{self.k["short"]} OK</b>'
                                 + ("" if pad.mode == "SDL" else f'<span style="color:{WARN}"> RAW</span>'))
        else:
            self.pad_lbl.setText(f'<span style="color:#7c8b9c">GAMEPAD </span><b style="color:{DANGER}">NOT FOUND</b>')

        hold = 0.0
        starts = [t for t in (self.arm_hold_start, self.btn_hold_start) if t is not None]
        if starts and not self.armed:
            hold = min(1.0, (now - min(starts)) / ARM_HOLD_S)
        style = ("armed" if self.armed else "disarmed")
        if style != self._arm_style:
            self._arm_style = style
            if self.armed:
                self.arm_btn.setStyleSheet(f"QPushButton {{ padding: 7px 18px; border-radius: 4px; border: 1px solid #2a6f5c;"
                                           f" background: qlineargradient(y1:0, y2:1, stop:0 #123a30, stop:1 #0e2c25); color: {ACCENT}; }}")
            else:
                self.arm_btn.setStyleSheet("QPushButton { padding: 7px 18px; border-radius: 4px; border: 1px solid #3a4653;"
                                           " background: qlineargradient(y1:0, y2:1, stop:0 #1b222b, stop:1 #151b23); color: #7c8b9c; }")
        self.arm_btn.setText("ARMED" if self.armed else (f"ARMING {hold * 100:.0f}%" if hold > 0 else "DISARMED"))

        # left panel
        for row, pct in zip(self.thr_rows, self.throttles):
            row.set(pct)
        self.gain_lbl.setText(f"{GAIN_STEPS[self.gain_idx]} %")      # space before the unit, e.g. "25 %"
        dz = self._deadzones()
        self.stick_l.set(pad.lx, pad.ly, pad.down("l3"), None if dz is None else max(dz["lx"], dz["ly"]))
        self.stick_r.set(pad.rx, 0.0, pad.down("r3"), None if dz is None else dz["rx"])
        self.l2_bar.set(pad.l2)
        self.r2_bar.set(pad.r2)
        for key, chip in self.chips.items():
            if key == "l2":
                chip.set(pad.l2 > 0.5)
            elif key == "r2":
                chip.set(pad.r2 > 0.5)
            elif key == "dpad":
                chip.set(pad.down("up") or pad.down("down") or pad.down("left") or pad.down("right"))
            else:
                chip.set(pad.down(key))
        self.tilt_lbl.setText(f"{self.tilt:+d}°")
        self.tilt_bar.set(self.tilt, WARN, max(abs(TILT_MIN), TILT_MAX))

        # telemetry
        self._update_metrics()
        roll, pitch, yaw = self._num("roll"), self._num("pitch"), self._num("yaw")
        for key, val, mx in (("ROLL", roll, 45), ("PITCH", pitch, 45),
                             ("YAW", None if yaw is None else ((yaw + 180) % 360) - 180, 180)):
            lbl, bar = self.imu_rows[key]
            lbl.setText("--" if val is None else f"{val:+.1f}°")
            bar.set(val or 0.0, ACCENT, mx)
        if yaw is None:
            self.heading_lbl.setText("--")
            self.cardinal_lbl.setText("")
        else:
            hdg = yaw % 360
            self.heading_lbl.setText(f"{hdg:03.0f}°")
            self.cardinal_lbl.setText(CARDINALS[int(round(hdg / 22.5)) % 16])
        v = self._num("voltage")
        self.volt_lbl.setText(f'<span style="color:{BRIGHT}">{"--" if v is None else f"{v:.2f}"}</span>'
                              f'<span style="font-size:{UNIT_PX}px; color:{MUTED}; font-weight:500"> V</span>')
        # bar: 12.0 V empty .. 16.8 V full (4S Li-ion); the voltage above is always shown, even below 12 V
        soc = None if v is None else max(0, min(100, round((v - BATT_EMPTY_V) / (BATT_FULL_V - BATT_EMPTY_V) * 100)))
        self.soc_bar.set(soc or 0)

        pulse = 0.625 + 0.375 * math.cos(2 * math.pi * now / 2)   # alarm fade: 2 s cycle, 25-100 %
        leak = self.tel.get("leak")
        if not linked or leak is None:
            self.st_leak.set("NO DATA", MUTED)
        else:
            if leak:                         # LEAK fades in and out
                self.st_leak.set("LEAK", DANGER, pulse)
            else:
                self.st_leak.set("DRY", ACCENT)
        self.st_link.set("UP" if linked else "DOWN", ACCENT if linked else DANGER)
        if pad.connected:
            self.st_pad.set("OK" if pad.mode == "SDL" else "RAW", ACCENT if pad.mode == "SDL" else WARN)
        else:                                # MISSING fades in and out, like LEAK
            self.st_pad.set("MISSING", DANGER, pulse)
        self.st_cmd.set(f"{RATE_HZ} Hz", TEXT)
        cause = self.tel.get("stm32_reset")
        if not linked or not isinstance(cause, str) or self.tel.get("stm32") is False:
            self.st_reset.set("NO DATA", MUTED)
        else:
            self.st_reset.set(cause.replace("_", "-"), STM32_RESET_TEXT.get(cause, ("", WARN))[1])

        # video frame + HUD
        self._update_video(now)
        self._update_rec()
        zh = 0.0                             # chip loading bar: zeroing (5 s) or clearing (1 s) hold
        if self.zero_hold_start is not None:
            zh = min(1.0, (now - self.zero_hold_start) / ZERO_HOLD_S)
        elif self.clear_hold_start is not None:
            zh = min(1.0, (now - self.clear_hold_start) / ZERO_CLEAR_HOLD_S)
        self.metrics["depth"].set_zero(self.tare is not None, zh, self.k["cross"])
        imp = self.metrics["depth"].imperial
        d = self._num("depth_m")
        if d is not None and self.tare is not None:
            d -= self.tare                   # HUD shows the same (zeroed) depth as the card
        self.video.set_state(
            roll=roll or 0.0, pitch=pitch or 0.0, heading=yaw or 0.0,
            depth=None if d is None else (d * 3.28084 if imp else d), depth_unit="ft" if imp else "m",
            armed=self.armed, arm_progress=hold, gain=GAIN_STEPS[self.gain_idx], tilt=self.tilt,
            start_btn=self.k["start"])

        # status bar
        if now < self.notice_until:
            self.msg_lbl.setText(self.notice)
        elif self.armed:
            self.msg_lbl.setText(f"Armed — streaming control frames at {RATE_HZ} Hz")
        elif not pad.connected:
            self.msg_lbl.setText(f"Connect a {self.k['short'].title().replace('Dualshock', 'DualShock')} to drive — see Help")
        else:
            self.msg_lbl.setText(f"LEAK — hold {self.k['start']} {ARM_HOLD_S:.0f} s to recover and re-arm (sensor must be dry)"
                                 if self.leak_alarmed else
                                 f"Controller ready — hold {self.k['start']} {ARM_HOLD_S:.0f} s to arm")
        self.tx_lbl.setText(f"TX {self.link.tx_count:,} pkt   │")
        self.rx_lbl.setText(f"RX {self.link.rx_count:,} pkt   │")
        lost = self.link.lost_total          # None until the Pi has reported ack / rx_cmds
        self.lost_lbl.setText(f"LOST {'--' if lost is None else f'{lost:,}'} pkt   │")

    # ---------------- recording ----------------
    @staticmethod
    def _rec_clock(seconds):
        s = int(seconds)
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"

    def toggle_recording(self):
        """REC button: start / stop recording the camera stream."""
        if self.video_rx is None:
            self.log("DENY", "Can't record — no camera stream in demo mode", WARN)
            return
        if self.video_rx.recording()["state"] != "off":
            self._stop_recording()
            return
        self._start_recording()

    def _start_recording(self, auto=False):
        """Start recording the camera stream (REC button, or AUTO_RECORD when video first arrives)."""
        start = datetime.now()
        # vehicle name first, then the start time: recordings/ROV-01_2026-11-01_22-36-54.mkv
        path = RECORDINGS_DIR / f"{filenames.stem(self.vehicle, start)}.mkv"
        try:
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.log("WARN", f"Can't record — {e}", WARN)
            return
        if self.video_rx.start_recording(path):
            self._rec_logged = None
            how = "Auto-recording" if auto else "Recording requested"
            self.log("REC", f"{how} — starts at the next key frame → recordings/{path.name}", DANGER)

    def _stop_recording(self, why=""):
        rec = self.video_rx.recording()
        if rec["state"] == "off":
            return
        self.video_rx.stop_recording()
        name = os.path.basename(rec["path"])
        if rec["state"] == "waiting":
            self.log("REC", "Recording cancelled — no video arrived, nothing saved", MUTED)
        else:
            self._note_rec(rec["path"])
            self.log("REC", f"Recording stopped{' (' + why + ')' if why else ''} — {self._rec_clock(rec['seconds'])}"
                            f" · {rec['bytes'] / 1e6:.1f} MB → recordings/{name}", DANGER,
                     {"video_time": self._rec_clock(rec["seconds"]), "video_file": name})

    def _note_rec(self, path):
        p = Path(path)
        if p not in self._session_recs:
            self._session_recs.append(p)

    def _update_rec(self):
        """REC button text / colour, the "started" log line and recording errors (UI timer)."""
        rec = self.video_rx.recording() if self.video_rx is not None else {"state": "off", "error": None}
        if rec.get("error"):
            self.log("WARN", rec["error"], WARN)
            self.video_rx.rec_error = None
        state = rec["state"]
        if state == "rec" and self._rec_logged != rec["path"]:
            self._rec_logged = rec["path"]
            self._note_rec(rec["path"])
            self.log("REC", f"Recording started → recordings/{os.path.basename(rec['path'])}", DANGER)
        if state == "rec":
            text = f"■ REC {self._rec_clock(rec['seconds'])}"
            if not self._video_was_live:
                text += " ⏸"                      # stream dropped: recording resumes when it's back
        else:
            text = {"waiting": "● REC …", "off": "● REC"}[state]
        if self.rec_btn.text() != text:
            self.rec_btn.setText(text)
        if state == "rec":
            tip = f"Recording to recordings/{os.path.basename(rec.get('path') or '')} — click to stop"
        elif state == "waiting":
            tip = "Waiting for the next key frame — click to cancel"
        else:
            tip = ("Record the camera stream to recordings/" if self.video_rx is not None
                   else "No camera in demo mode — recording needs the live stream")
        if self.rec_btn.toolTip() != tip:
            self.rec_btn.setToolTip(tip)
        style = state if self.video_rx is not None else "disabled"
        if style != self._rec_style:
            self._rec_style = style
            css = {"off": "border: 1px solid #3a4653; background: #151b23; color: #c9d3de;",
                   "disabled": f"border: 1px solid {BORDER2}; background: #121820; color: {MUTED};",
                   "waiting": "border: 1px solid #7f2b2e; background: #1f1214; color: #ffb3b4;",
                   "rec": "border: 1px solid #ff6b6e; background: #3a1416; color: #ff6b6e;"}[style]
            self.rec_btn.setStyleSheet(f"QPushButton {{ padding: 7px 14px; border-radius: 4px; {css} }}"
                                       f"QPushButton:hover {{ border-color: #ff6b6e; color: #fff; }}")

    def _on_new_frame(self):
        """A new camera frame is ready (signal from the receive thread): show it now."""
        if not self._done:
            self._update_video(time.monotonic())

    def _update_video(self, now):
        if self.video_rx is None:
            return
        img, fid, status = self.video_rx.latest()
        if fid != self._video_id:
            self._video_id = fid
            self._video_last_new = now
        live = img is not None and now - self._video_last_new < VIDEO_STALE_S
        if live and not self._video_was_live:
            self.log("VIDEO", f"Camera stream {status}", ACCENT)
            # AUTO_RECORD: first live video of this session starts REC (only once, and only if
            # REC isn't already on). After that REC is the pilot's: stopping it isn't undone.
            if AUTO_RECORD and not self._auto_rec_done:
                self._auto_rec_done = True
                if self.video_rx.recording()["state"] == "off":
                    self._start_recording(auto=True)
        elif self._video_was_live and not live:
            self.log("VIDEO", "Camera stream lost", WARN)
        self._video_was_live = live
        self.video.set_video(img, live, status)

    def closeEvent(self, e):
        # Never leave the console with live thrusters: closing is refused while armed.
        # (Ctrl+C in the terminal uses force_close(), which disarms first.)
        if self.armed and not self._force_close:
            e.ignore()
            self.log("DENY", f"Disarm the ROV before leaving the console (tap {self.k['start']} or click ARMED)", WARN)
            self.notice = "Disarm the ROV before leaving the console"
            self.notice_until = time.monotonic() + 4.0
            return
        if not self._done:
            self._done = True
            self.timer.stop()
            self.ui_timer.stop()
            self.loss_timer.stop()
            if self.video_rx is not None:
                self._stop_recording("console closed")
                self.video_rx.stop()      # frees the UDP video port for the next session
            self.armed = False
            for _ in range(3):   # make sure the Pi sees a disarmed frame on exit
                self.link.send(False, [0] * 6, self.tilt)
            self.link.close()
            # Exit dialogs. The ROV is already disarmed and the link closed, so nothing is sent
            # while they are open. Skipped on Ctrl+C / program exit (force_close), where the
            # recordings and the log are simply kept.
            # 1. Recordings made this session: YES keeps the ticked ones and saves the log
            #    without asking; NO deletes them all and goes on to the Session Log window.
            show_log = not self._force_close and not self.demo   # demo: nothing saved, no window
            recs = [p for p in self._session_recs if p.exists()]
            if recs and not self._force_close:
                dlg = ExitRecordingDialog(self, recs, scale=fs(100) / 100)
                dlg.exec()
                for name in dlg.kept:
                    self.log("REC", f"Recording kept → recordings/{name}", DANGER)
                for name in dlg.deleted:
                    self.log("REC", f"Recording deleted → recordings/{name}", MUTED)
                for err in dlg.errors:
                    self.log("WARN", err, WARN)
                if dlg.choice == ExitRecordingDialog.SAVE:
                    show_log = False
                    self.log("LOG", f"Event log saved → logs/{self.log_file.path.name}" if self.log_file.path
                             else "Event log not saved — no log file", MUTED)
            self.log("SYS", "Console closed", BLUE)
            self.log_file.close()
            # 2. Session log preview: SAVE / EXPORT... / DISCARD.
            if show_log:
                ExitLogDialog(self, self.log_file, scale=fs(100) / 100).exec()
            self.closed.emit()
        super().closeEvent(e)

    def force_close(self):
        """Disarm, send zero frames and close even if armed (Ctrl+C / program exit)."""
        self.armed = False
        self._force_close = True
        self.close()