"""VIEW RECORDINGS card: camera recordings in recordings/ - built-in player, events, export.

Also the video view and seek bar it uses (VideoView, SeekBar)."""

import re
import threading
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QListWidget, QListWidgetItem, QMenu,
                               QSizePolicy, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
                               QSlider, QVBoxLayout, QWidget)

from command_center_py.config import RECORDINGS_DIR
from command_center_py.ui.console.exit_log_dialog import downloads_dir
from command_center_py.ui.menu.cards import (Card, LIST_CSS, OK_BORDER, OK_GREEN, OK_TEXT,
                                             RED_BORDER, ResizeGrip, SOFT, button, slab)
from command_center_py.ui.theme import (ACCENT, BORDER, BORDER2, BRIGHT, CONSOLE_FONT_SCALE, DANGER, GRID,
                                        HEAD, LABEL, MUTED, WARN, WELL, lab, mono)
from command_center_py.video.player import VideoPlayer
from command_center_py.video import overlay
from command_center_py.video.recordings import (ExportCancelled, clock, events_for, export_events, export_mp4,
                                                export_mp4_readings, list_recordings, readings_for)


class RecordingsCard(Card):
    """RECORDINGS: camera recordings in recordings/ (console REC button), newest first.

    Left: the recordings (start time, file name). Middle: the built-in
    player (PyAV, see video/player.py) with play / pause, -3 / -1 / +1 / +3 s and a seek bar.
    Right: every event logged while that file was recording (from logs/); click one to jump.
    The left and right columns can be widened by dragging the dividers beside the video.
    While the video plays, each event lights up (green) while the video time shown is its time (same second),
    and the list scrolls to keep the next event (at or after the video time) at the top.
    Sensor readings at that moment (DATA rows logged every TELEM_LOG_S): a box in the video's
    top-left corner (video/overlay.py). SAVE FRAME... saves the
    picture with the box; EXPORT... offers the video with the box burned in (re-encoded).
    Footer: OPEN FOLDER, SAVE FRAME... (PNG of the frame on screen), EXPORT... (the video as .mp4,
    or its marks, events and readings as .xlsx / .csv), DELETE (click twice), CLOSE.
    Keys: Space play / pause, Left / Right -3 / +3 s (with Shift -1 / +1 s), Up / Down another
    recording, Esc close. Opens filling the menu window; resizable from the bottom-right corner.
    Drawn at the console's text size (CONSOLE_FONT_SCALE), like VIEW LOGS.
    """

    MIN_W, MIN_H = 960, 520
    STEP_S = 3.0          # ◀◀ / ▶▶, ← / →
    FINE_S = 1.0          # ◀ / ▶, Shift+← / →

    def __init__(self, on_close):
        z = lambda v: round(v * CONSOLE_FONT_SCALE)          # same sizes as VIEW LOGS
        super().__init__("RECORDINGS", 1180, scale=CONSOLE_FONT_SCALE)
        list_css = LIST_CSS.replace("padding: 8px 10px", f"padding: {z(8)}px {z(10)}px")
        self._on_close = on_close
        self.close_btn.clicked.connect(self.close_card)
        self.recs = []
        self.marks = []
        self.player = VideoPlayer()
        self._del_armed = False
        self._last_err = None

        h = QHBoxLayout(self.body)
        h.setContentsMargins(z(14), z(14), z(14), z(10))
        h.setSpacing(z(14))

        self.list = QListWidget()
        self.list.setMinimumWidth(z(160))           # drag the divider to widen (see split below)
        self.list.setWordWrap(True)                 # long file names wrap instead of being cut off
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)   # and re-wrap when the column is resized
        self.list.setFont(mono(z(12)))
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setStyleSheet(list_css)
        self.list.setItemDelegate(_WrapDelegate(self.list, z(10), z(8)))
        self.list.currentRowChanged.connect(self._show)

        mid_w = QWidget()
        mid = QVBoxLayout(mid_w)
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(z(8))
        self.info = lab("", z(12), SOFT)
        self.info.setWordWrap(True)
        mid.addWidget(self.info)
        self.view = VideoView(z(12))
        mid.addWidget(self.view, 1)
        ctl = QHBoxLayout()
        ctl.setSpacing(z(6))
        small = (f"padding: {z(6)}px {z(10)}px; border: 1px solid {GRID}; border-radius: 3px; background: {HEAD}; color: {SOFT};",
                 f"border-color: {ACCENT}; color: {ACCENT};")
        self.back_btn = button("◀◀ 3 s", z(11), None, *small)
        self.back_btn.clicked.connect(lambda: self.step(-self.STEP_S))
        self.back1_btn = button("◀ 1 s", z(11), None, *small)
        self.back1_btn.clicked.connect(lambda: self.step(-self.FINE_S))
        self.play_btn = button("▶ PLAY", z(11), z(96),
                               f"padding: {z(6)}px 0; border: 1px solid {OK_BORDER}; border-radius: 3px; background: {OK_GREEN}; color: {ACCENT};",
                               f"border-color: {ACCENT}; color: {OK_TEXT};")
        self.play_btn.clicked.connect(self.player.toggle)
        self.fwd1_btn = button("1 s ▶", z(11), None, *small)
        self.fwd1_btn.clicked.connect(lambda: self.step(self.FINE_S))
        self.fwd_btn = button("3 s ▶▶", z(11), None, *small)
        self.fwd_btn.clicked.connect(lambda: self.step(self.STEP_S))
        self.seek = SeekBar(CONSOLE_FONT_SCALE)
        self.seek.jumped.connect(self.player.seek)
        self.time_lbl = lab("00:00 / 00:00", z(12), SOFT)
        for w_ in (self.back_btn, self.back1_btn, self.play_btn, self.fwd1_btn, self.fwd_btn):
            ctl.addWidget(w_)
        ctl.addWidget(self.seek, 1)
        ctl.addWidget(self.time_lbl)
        mid.addLayout(ctl)
        # sensor readings at the current video time (readings_for: the 1 s DATA rows)
        self.readings, self._read_t = [], []

        right_w = QWidget()
        right = QVBoxLayout(right_w)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(z(6))
        right.addWidget(slab("EVENTS IN THIS RECORDING", z(10), LABEL, QFont.Weight.Bold, 1.0))
        self.marks_list = QListWidget()
        self.marks_list.setMinimumWidth(z(180))     # drag the divider to widen (see split below)
        self.marks_list.setFont(mono(z(11)))
        self.marks_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.marks_list.setWordWrap(True)
        self.marks_list.setResizeMode(QListWidget.ResizeMode.Adjust)   # re-wrap when the column is resized
        self.marks_list.setStyleSheet(list_css)
        self.marks_list.setItemDelegate(_WrapDelegate(self.marks_list, z(10), z(8)))
        self.marks_list.itemClicked.connect(self._jump_to_mark)
        # the highlight follows the video (_light_marks), so more than one row can be lit at once
        self.marks_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self._lit = set()                         # rows lit last tick
        self._anchor = -1                         # row last scrolled to the top (None = past the last)
        right.addWidget(self.marks_list, 1)
        self.marks_hint = lab("Click an event to jump to it.", z(10), MUTED)
        self.marks_hint.setWordWrap(True)
        right.addWidget(self.marks_hint)

        # recordings | video | events, with draggable dividers like VIEW LOGS: a thin teal line
        # shows on a divider while hovered; a wider window widens the video, not the columns
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)                  # no column can be dragged shut
        split.setHandleWidth(z(14))                          # same gap as before
        split.setStyleSheet(
            "QSplitter::handle { background: transparent; }"
            f"QSplitter::handle:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
            f" stop:0 transparent, stop:0.45 transparent, stop:0.45 {ACCENT}, stop:0.55 {ACCENT},"
            f" stop:0.55 transparent, stop:1 transparent); }}")
        for w_ in (self.list, mid_w, right_w):
            split.addWidget(w_)
        for i, stretch in enumerate((0, 1, 0)):
            split.setStretchFactor(i, stretch)
        split.setSizes([z(160), 10 ** 4, z(180)])            # the columns start at their narrowest
        h.addWidget(split, 1)

        # footer: OPEN FOLDER  DELETE  status ........ SAVE FRAME…  EXPORT…  CLOSE
        folder = button("OPEN FOLDER", z(11), None, *small)
        folder.clicked.connect(self._open_folder)
        self.foot_lay.addWidget(folder)
        self.frame_btn = button("SAVE FRAME…", z(11), None, *small)
        self.frame_btn.clicked.connect(self._save_frame)
        self.export_btn = button("EXPORT…", z(11), None, *small)
        self.export_btn.setToolTip("Save the video as .mp4 (plays anywhere), with or without the readings box,\n"
                                   "or its marks, events and readings as Excel / CSV")
        self.export_btn.clicked.connect(self._export_menu)
        self._exp = None                      # running MP4 export: {"name", "frac", "done", "error", "path"}
        self.del_btn = button("DELETE", z(11), z(190),
                              f"padding: {z(6)}px 0; border: 1px solid {RED_BORDER}; border-radius: 3px; background: #2a1416; color: {DANGER};",
                              f"border-color: {DANGER};")
        self.del_btn.clicked.connect(self._delete)
        self.foot_lay.addWidget(self.del_btn)
        self.status = lab("", z(11), LABEL)
        self.status.setWordWrap(True)
        self.foot_lay.addWidget(self.status, 1)
        self.foot_lay.addWidget(self.frame_btn)
        self.foot_lay.addWidget(self.export_btn)
        close = button("CLOSE", z(11), z(84),
                       f"padding: {z(6)}px 0; border: 1px solid {GRID}; border-radius: 3px; background: #1a2029; color: {BRIGHT};",
                       f"border-color: {ACCENT}; color: {ACCENT};")
        close.clicked.connect(self.close_card)
        self.foot_lay.addWidget(close)
        disabled = f" QPushButton:disabled {{ color: {MUTED}; border-color: {BORDER2}; background: transparent; }}"
        for b in (self.back_btn, self.back1_btn, self.play_btn, self.fwd1_btn, self.fwd_btn, self.frame_btn,
                  self.export_btn, self.del_btn):
            b.setStyleSheet(b.styleSheet() + disabled)

        self.layout().setStretchFactor(self.body, 1)
        self.setFixedSize(1640, 860)             # opening size; never bigger than the menu window allows
        self.grip = ResizeGrip(self, self.MIN_W, self.MIN_H)
        self.add_maximize(self.grip)           # "maximised" = fills the menu window and follows its size
        self.max_btn.hide()                    # ...but no maximise / restore button,
        self._head.removeEventFilter(self)     # and double-clicking the title does nothing
        self.timer = QTimer(self)
        self.timer.setInterval(33)                # ~30 fps display refresh while open
        self.timer.timeout.connect(self._tick)

    # ---------------- lifecycle ----------------
    def opened(self):
        """Called each time the card is shown: re-reads recordings/. Opens maximised (the whole
        menu window)."""
        if self._restore is None:
            self.toggle_maximize()
        else:
            self.refit()                         # already maximised: follow the menu's size
        self.recs = list_recordings()
        self.list.blockSignals(True)
        self.list.clear()
        for r in self.recs:                  # date and file name; length, size and events show when picked
            self.list.addItem(QListWidgetItem(f"{r.started}\n{r.path.name}"))
        self.list.blockSignals(False)
        self._say(LABEL, "")
        self.list.setCurrentRow(0 if self.recs else -1)
        self._show(self.list.currentRow())
        self.timer.start()

    def close_card(self):
        self.timer.stop()
        self.player.close()
        self._disarm_delete()
        self._on_close()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        g = self.grip
        g.move(self.width() - g.width() - 2, self.height() - g.height() - 2)
        g.raise_()

    def current(self):
        i = self.list.currentRow()
        return self.recs[i] if 0 <= i < len(self.recs) else None

    def _show(self, i):
        self._disarm_delete()
        r = self.current()
        self.player.close()
        self.marks_list.clear()
        self._lit = set()
        self._anchor = -1
        self.readings, self._read_t = [], []
        has = r is not None
        for b in (self.back_btn, self.back1_btn, self.play_btn, self.fwd1_btn, self.fwd_btn, self.frame_btn,
                  self.export_btn, self.del_btn):
            b.setEnabled(has)
        if self._exp is not None and not self._exp["done"]:
            # one export at a time (a readings export keeps CANCEL EXPORT); no DELETE while a file is being read
            self.export_btn.setEnabled(self._exp.get("cancel") is not None)
            self.del_btn.setEnabled(False)
        if not has:
            self.info.setText("")
            self.view.set_image(None, "No recordings yet. Use ● REC in the console to record the camera.")
            self.seek.setRange(0, 0)
            self.time_lbl.setText("00:00 / 00:00")
            self.marks_hint.setText("")
            return
        self.info.setText(f"recordings/{r.path.name}\n{r.vehicle}  ·  started {r.started}  ·  "
                          f"{clock(r.length) if r.length is not None else 'length unknown'}  ·  {r.size_text()}")
        self.marks = events_for(r)
        for t, local, tag, text in self.marks:
            it = QListWidgetItem(f"{clock(t)}   {tag}\n{text}")      # video time and tag (no clock time)
            it.setData(Qt.ItemDataRole.UserRole, t)
            self.marks_list.addItem(it)
        self.marks_hint.setText("Click an event to jump to it." if self.marks
                                else "No events were logged while this was recording.")
        self.readings = readings_for(r)
        self._read_t = [t for t, _ in self.readings]
        self.seek.setRange(0, int(round((r.length or 0) * 10)))
        self.seek.setValue(0)
        self.view.set_image(None, "Loading…")
        self.player.open(r.path, r.length)

    def step(self, d):
        _, pos, _, _ = self.player.state()
        self.player.seek(pos + d)

    def select(self, d):
        if self.recs:
            self.list.setCurrentRow(max(0, min(len(self.recs) - 1, self.list.currentRow() + d)))

    def _jump_to_mark(self, item):
        t = item.data(Qt.ItemDataRole.UserRole)
        if t is not None:
            self.player.seek(max(0.0, float(t)))

    def _tick(self):
        self._export_tick()
        img, pos, length, playing = self.player.state()
        if self.current() is None:
            return
        if self.player.error and self.player.error != self._last_err:
            self._last_err = self.player.error
            self._say(DANGER, self.player.error)
        self.view.set_image(img, "" if img is not None else ("Loading…" if not self.player.error else "Can't play this file"))
        if length and self.seek.maximum() != int(round(length * 10)):
            self.seek.setRange(0, int(round(length * 10)))
        if not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(int(round(pos * 10)))
            self.seek.blockSignals(False)
        self.time_lbl.setText(f"{clock(pos)} / {clock(length) if length else '--:--'}")
        self._light_marks(pos)
        self._show_reading(pos)
        text = "⏸ PAUSE" if playing else "▶ PLAY"
        if self.play_btn.text() != text:
            self.play_btn.setText(text)

    def _show_reading(self, pos):
        """Readings box over the video: the latest DATA row at or before pos. A row more than 3 s
        old means no readings then (link down), so the values show as --. No box on recordings
        without readings."""
        self.view.set_reading(overlay.reading_at(self.readings, self._read_t, pos) if self.readings else None)

    def _light_marks(self, pos):
        """Highlight the events logged at the same second of video as pos (play, seek or
        step alike), and keep the next event (the first at or after pos) at the top of the list.
        It only scrolls when that event changes, so the list can still be scrolled by hand."""
        # event times are whole seconds (mm:ss), so this matches the time shown under the video
        lit = {i for i, (t, *_rest) in enumerate(self.marks) if int(t) == int(pos)}
        shown = {self.marks_list.row(it) for it in self.marks_list.selectedItems()}
        if lit != shown:                          # (a click can change the selection too)
            for i in range(self.marks_list.count()):
                self.marks_list.item(i).setSelected(i in lit)
        self._lit = lit
        # next event: the first whose second is now or later (marks are sorted by video time)
        anchor = next((i for i, (t, *_rest) in enumerate(self.marks) if int(t) >= int(pos)), None)
        if anchor != self._anchor:
            self._anchor = anchor
            if anchor is None:                    # past the last event: show the end of the list
                self.marks_list.scrollToBottom()
            else:                                 # as near the top as the list can scroll
                self.marks_list.scrollToItem(self.marks_list.item(anchor),
                                             QAbstractItemView.ScrollHint.PositionAtTop)

    def _say(self, color, text):
        self.status.setStyleSheet(f"color: {color}; background: transparent;")
        self.status.setText(text)

    # ---------------- footer ----------------
    def _open_folder(self):
        try:
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._say(DANGER, f"Can't open recordings/ — {e}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(RECORDINGS_DIR)))

    def _save_frame(self):
        r = self.current()
        img, pos, _, _ = self.player.state()
        if r is None or img is None:
            return
        self.player.pause()
        start = Path(downloads_dir())
        name = f"{r.path.stem}_{clock(pos).replace(':', '-')}.png"
        path, _ = QFileDialog.getSaveFileName(self.window(), "Save Frame", str(start / name), "PNG image (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        if self.readings:                         # the readings box, as on screen
            img = img.copy()
            p = QPainter(img)
            overlay.draw_readings(p, QRectF(0, 0, img.width(), img.height()),
                                  overlay.reading_at(self.readings, self._read_t, pos), overlay.EXPORT_TEXT)
            p.end()
        if img.save(path, "PNG"):
            self._say(ACCENT, f"Saved {Path(path).name} ({clock(pos)})")
        else:
            self._say(DANGER, f"Could not save {Path(path).name}")

    def _export_menu(self):
        """EXPORT...: a menu of what to export, then a Save dialog for it. While a "Video with
        readings box" export runs, the button reads CANCEL EXPORT and stops it instead."""
        st = self._exp
        if st is not None and not st["done"]:
            if st.get("cancel") is not None and not st["cancel"].is_set():
                st["cancel"].set()                # the export thread stops at its next frame
                self.export_btn.setEnabled(False)
                self._say(WARN, f"Cancelling {st['name']}…")
            return
        r = self.current()
        if r is None:
            return
        m = QMenu(self)
        m.setStyleSheet(f"QMenu {{ background: {HEAD}; color: {SOFT}; border: 1px solid {BORDER2}; }}"
                        f"QMenu::item {{ padding: 6px 18px; }}"
                        f"QMenu::item:selected {{ background: {BORDER}; color: {BRIGHT}; }}"
                        f"QMenu::item:disabled {{ color: {MUTED}; }}")
        m.setFont(self.export_btn.font())
        m.addAction("Video (.mp4)", lambda: self._export("mp4"))
        burn = m.addAction("Video with readings box (.mp4)" if self.readings
                           else "Video with readings box (.mp4) — no readings in this recording",
                           lambda: self._export("mp4_readings"))
        burn.setEnabled(bool(self.readings))
        m.addSeparator()
        has_data = bool(self.marks or self.readings)
        events = m.addAction("Marks, events and readings (Excel .xlsx or CSV .csv)" if has_data
                             else "Marks, events and readings (Excel .xlsx or CSV .csv) — none in this recording",
                             lambda: self._export("events"))
        events.setEnabled(has_data)
        # open above the button (it sits in the footer): bottom edge on the button's top edge;
        # below it instead if there's no room above on this screen
        b = self.export_btn
        above = b.mapToGlobal(b.rect().topLeft()) - QPoint(0, m.sizeHint().height())
        screen = b.screen().availableGeometry()
        m.exec(above if above.y() >= screen.top() else b.mapToGlobal(b.rect().bottomLeft()))

    def _export(self, kind):
        """kind: "mp4" (plain copy), "mp4_readings" (readings box burned in) or "events"."""
        r = self.current()
        if r is None or (self._exp is not None and not self._exp["done"]):
            return
        self.player.pause()
        start = Path(downloads_dir())
        burn = kind == "mp4_readings"
        if kind == "events":
            types = {"Excel workbook (*.xlsx)": ".xlsx", "CSV (*.csv)": ".csv"}
            name = r.path.stem + ".xlsx"
        else:
            types = {"MP4 video (*.mp4)": ".mp4"}
            name = r.path.stem + ("_readings" if burn else "") + ".mp4"
        path, chosen = QFileDialog.getSaveFileName(self.window(), "Export Recording", str(start / name),
                                                   ";;".join(types))
        if not path:
            return
        ext = Path(path).suffix.lower()
        if ext not in types.values():            # no / other extension: use the chosen type's
            ext = types.get(chosen, next(iter(types.values())))
            path += ext
        if ext == ".mp4":
            # in the background (a plain copy takes seconds, with readings a few minutes);
            # progress shows in the footer
            # readings export (minutes): cancellable; plain copy (seconds): not
            st = {"name": Path(path).name, "frac": 0.0, "done": False, "error": None,
                  "cancel": threading.Event() if burn else None, "cancelled": False}
            self._exp = st

            def run():
                try:
                    if burn:
                        export_mp4_readings(r, path, lambda f: st.__setitem__("frac", f), st["cancel"])
                    else:
                        export_mp4(r, path, lambda f: st.__setitem__("frac", f))
                except ExportCancelled:
                    st["cancelled"] = True
                except Exception as e:           # disk full, file open in another program, ...
                    st["error"] = f"Export failed — {e}"
                st["done"] = True

            threading.Thread(target=run, name="export-mp4", daemon=True).start()
            if burn:                              # the button becomes CANCEL EXPORT until it's done
                self.export_btn.setText("CANCEL EXPORT")
                self.export_btn.setToolTip("Stop this export; the unfinished file is deleted")
            else:
                self.export_btn.setEnabled(False)
            self.del_btn.setEnabled(False)
            self._say(WARN, f"Exporting {st['name']}…")          # yellow while it runs
            return
        try:
            n, k = export_events(r, path)
        except ImportError:
            self._say(DANGER, "Excel export needs openpyxl — run: python -m pip install -r py_requirements.txt")
            return
        except Exception as e:
            self._say(DANGER, f"Export failed — {e}")
            return
        self._say(ACCENT, f"Exported {Path(path).name} ({n} event{'' if n == 1 else 's'}, "
                          f"{k} reading{'' if k == 1 else 's'})")

    def _export_tick(self):
        st = self._exp
        if st is None:
            return
        if not st["done"]:
            self._say(WARN, f"Exporting {st['name']}…  {st['frac'] * 100:.1f} %")
            return
        self._exp = None
        has = self.current() is not None
        self.export_btn.setText("EXPORT…")
        self.export_btn.setToolTip("Save the video as .mp4 (plays anywhere), with or without the readings box,\n"
                                   "or its marks, events and readings as Excel / CSV")
        self.export_btn.setEnabled(has)
        self.del_btn.setEnabled(has)
        if st.get("cancelled"):
            self._say(WARN, f"Export cancelled — {st['name']} not saved")
        elif st["error"]:
            self._say(DANGER, st["error"])
        else:
            self._say(ACCENT, f"Exported {st['name']}")

    def _delete(self):
        r = self.current()
        if r is None:
            return
        if not self._del_armed:              # first click arms, second deletes
            self._del_armed = True
            self.del_btn.setText("CLICK AGAIN TO DELETE")
            self._say(WARN, f"Deletes {r.path.name}. Can't be undone.")
            QTimer.singleShot(4000, self._disarm_delete)
            return
        self.player.close()                  # Windows can't delete a file that is open
        err = r.delete()
        if err:
            self._disarm_delete()
            self._say(DANGER, err)
            self._show(self.list.currentRow())
            return
        row = self.list.currentRow()
        self.opened()
        if self.recs:
            self.list.setCurrentRow(min(row, len(self.recs) - 1))
        self._say(LABEL, f"Deleted {r.path.name}")

    def _disarm_delete(self):
        if self._del_armed:
            self._del_armed = False
            self.del_btn.setText("DELETE")
            self._say(LABEL, "")

    def key(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.close_card()
        elif k == Qt.Key.Key_Space:
            self.player.toggle()
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right):      # Shift: the 1 s step
            fine = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            d = self.FINE_S if fine else self.STEP_S
            self.step(-d if k == Qt.Key.Key_Left else d)
        elif k == Qt.Key.Key_Up:
            self.select(-1)
        elif k == Qt.Key.Key_Down:
            self.select(1)
        else:
            return False
        return True


class _WrapDelegate(QStyledItemDelegate):
    """List rows whose text wraps to the column's real width (inside the style sheet's
    padding), so nothing is cut off at the right edge however narrow the column is dragged.
    Long names without spaces (file names) can also break after _ - / and ."""

    BREAK = re.compile(r"([_/\-.])")

    def __init__(self, view, pad_x, pad_y):
        super().__init__(view)
        self.view, self.pad_x, self.pad_y = view, pad_x, pad_y

    def _text(self, index):
        return self.BREAK.sub("\\1\u200b", str(index.data() or ""))   # zero-width space: a place to wrap

    def sizeHint(self, option, index):
        w = max(20, self.view.viewport().width() - 2 * self.pad_x)
        r = QFontMetrics(self.view.font()).boundingRect(QRect(0, 0, w, 10 ** 6),
                                                         Qt.TextFlag.TextWordWrap, self._text(index))
        return QSize(self.view.viewport().width(), r.height() + 2 * self.pad_y + 1)

    def paint(self, p, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""                                       # background, border, selection from the style sheet
        opt.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, p, opt.widget)
        on = opt.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setFont(self.view.font())
        p.setPen(QColor(BRIGHT if on else LABEL))           # same colours as the style sheet's
        p.drawText(option.rect.adjusted(self.pad_x, self.pad_y, -self.pad_x, -self.pad_y),
                   Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._text(index))
        p.restore()


class VideoView(QWidget):
    """Paints a QImage letterboxed (aspect kept) on black; a message when there is none."""

    def __init__(self, text_px=12):
        super().__init__()
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.text_px = text_px              # size of the "No recording selected" message
        self.image = None
        self.message = "No recording selected"
        self.reading = None                 # sensor readings shown in the box (None = no box)

    def set_image(self, img, message=""):
        self.image, self.message = img, message
        self.update()

    def set_reading(self, r):
        """r: a reading row for the box ({} = no reading then: values --), None = no box."""
        if r is not self.reading:
            self.reading = r
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        if self.image is not None and not self.image.isNull():
            iw, ih = self.image.width(), self.image.height()
            k = min(self.width() / iw, self.height() / ih)
            w, h = iw * k, ih * k
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            pic = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
            p.drawImage(pic, self.image)
            if self.reading is not None:     # readings box in the picture's top-left corner
                overlay.draw_readings(p, pic, self.reading)
        if self.message:
            p.setFont(mono(self.text_px))
            p.setPen(QColor(LABEL))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
        p.setPen(QColor(BORDER))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))


class SeekBar(QSlider):
    """Horizontal slider in tenths of a second; a click jumps straight to that spot."""

    jumped = Signal(float)          # seconds

    def __init__(self, scale=1.0):
        super().__init__(Qt.Orientation.Horizontal)
        z = lambda v: round(v * scale)
        self.setRange(0, 0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: {z(6)}px; background: {WELL}; border: 1px solid {BORDER2}; border-radius: 3px; }}"
            f"QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}"
            f"QSlider::handle:horizontal {{ width: {z(14)}px; margin: -{z(5)}px 0; border-radius: {z(7)}px; background: #eaf2fa;"
            f" border: 1px solid {GRID}; }}")
        self.sliderReleased.connect(lambda: self.jumped.emit(self.value() / 10))

    def mousePressEvent(self, e):
        span = self.maximum() - self.minimum()
        if e.button() == Qt.MouseButton.LeftButton and span > 0:
            x = e.position().x()
            handle_x = (self.value() - self.minimum()) / span * self.width()
            if abs(x - handle_x) > 10:          # a click on the bar (not the handle): jump there
                v = round(self.minimum() + span * max(0.0, min(1.0, x / max(1, self.width()))))
                self.setValue(v)
                self.jumped.emit(v / 10)
                return
        super().mousePressEvent(e)             # on the handle: normal dragging
