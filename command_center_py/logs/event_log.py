"""
Event log file: every line of the console's EVENT LOG, saved to a CSV file.

One file per console session in LOGS_DIR (config.py), named by the vehicle and then the
local start time, e.g. logs/DEMO_2026-10-31_23-44-18.csv (see logs/filenames.py). Opens in Excel (UTF-8 with BOM, so
°, — and · show correctly).

Columns, one row per event, SI units:
    local_time        2026-10-31 23:44:18.123   (this laptop's clock and time zone)
    utc_offset        -07:00                    (local_time minus UTC)
    utc_time          2026-11-01 06:44:18.123
    tag               SYS, CFG, LINK, MARK, ...  (same as the on-screen log)
    message           the on-screen text
    depth_m ... leak  telemetry snapshot - filled on MARK (operator mark) rows and on DATA
                      rows, empty where the value was not available (sensor faulted, link down)
    video_time        mm:ss into the camera recording, and its file name, on every row
    video_file        logged while REC was on (empty otherwise)

DATA rows: the sensor readings, saved every TELEM_LOG_S (config.py) while telemetry is
coming in, with an empty message. They are kept apart from the events in memory (`readings`,
not `rows`), so the event tables, operator marks and VIEW RECORDINGS events never show them.

Each row is written straight to disk (flushed), so the file is complete up to the last
event even if the program or laptop crashes.
"""

import csv
from datetime import datetime, timezone

from command_center_py.logs import filenames
from command_center_py.config import LOGS_DIR

SNAPSHOT_FIELDS = ["depth_m", "rel_depth_m", "pressure_kpa", "water_temp_c", "internal_temp_c",
                   "roll_deg", "pitch_deg", "yaw_deg", "heading_deg", "heading_cardinal",
                   "battery_v", "camera_tilt_deg", "gain_pct", "leak", "video_time", "video_file"]
FIELDS = ["local_time", "utc_offset", "utc_time", "tag", "message"] + SNAPSHOT_FIELDS

# Column headings (SI units) for the exit preview, Excel and PDF exports.
LABELS = {"local_time": "Local time", "utc_offset": "UTC offset", "utc_time": "UTC time",
          "tag": "Tag", "message": "Message", "depth_m": "Depth (m)", "rel_depth_m": "Rel. depth (m)",
          "pressure_kpa": "Pressure (kPa)", "water_temp_c": "Water (°C)", "internal_temp_c": "Internal (°C)",
          "roll_deg": "Roll (°)", "pitch_deg": "Pitch (°)", "yaw_deg": "Yaw (°)",
          "heading_deg": "Heading (°)", "heading_cardinal": "Compass", "battery_v": "Battery (V)",
          "camera_tilt_deg": "Camera tilt (°)", "gain_pct": "Thrust gain (%)",
          "leak": "Leak", "video_time": "Video time", "video_file": "Video file"}
EVENT_COLS = ["local_time", "utc_time", "tag", "message"]
MARK_COLS = ["local_time", "utc_time"] + SNAPSHOT_FIELDS
READING_COLS = MARK_COLS                   # DATA rows: the same columns as an operator mark
DATA_TAG = "DATA"                          # tag of the TELEM_LOG_S sensor-reading rows


def _offset(dt):
    """UTC offset of an aware datetime as +HH:MM / -HH:MM."""
    mins = round(dt.utcoffset().total_seconds() / 60)
    sign = "-" if mins < 0 else "+"
    return f"{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def _stamp(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


class EventLogFile:
    """Writes event-log rows to a new CSV file. Never raises: if the file can't be
    opened or written, `error` says why and the console carries on without it."""

    def __init__(self, vehicle, save=True):
        """save=False (DEMO MODE): rows are kept in memory only; no file is created."""
        self.vehicle = vehicle or "ROV"
        self.rows = []          # every event row also kept in memory: exit preview and exports
        self.readings = []      # DATA rows (sensor readings), kept apart from the events
        self.path = None
        self.error = None
        self._f = None
        self._w = None
        if not save:
            return
        start = datetime.now().astimezone()
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            # vehicle name first, then the start time: logs/ROV-01_2026-11-01_22-36-47.csv
            self.path = LOGS_DIR / f"{filenames.stem(vehicle, start)}.csv"
            n = 2
            while self.path.exists():   # two consoles opened in the same second
                self.path = LOGS_DIR / f"{filenames.stem(vehicle, start, n)}.csv"
                n += 1
            self._f = open(self.path, "w", newline="", encoding="utf-8-sig")
            self._w = csv.DictWriter(self._f, fieldnames=FIELDS, extrasaction="ignore")
            self._w.writeheader()
            self._f.flush()
        except OSError as e:
            self.error = f"Event log file not saved — {e}"
            self._f = None

    def write(self, when_utc, tag, msg, snapshot=None):
        """when_utc: aware datetime in UTC. snapshot: dict of SNAPSHOT_FIELDS (MARK rows)."""
        local = when_utc.astimezone()
        row = {"local_time": _stamp(local), "utc_offset": _offset(local),
               "utc_time": _stamp(when_utc.astimezone(timezone.utc)), "tag": tag, "message": msg}
        for k, v in (snapshot or {}).items():
            row[k] = "" if v is None else v
        (self.readings if tag == DATA_TAG else self.rows).append(row)
        if self._f is None:
            return
        try:
            self._w.writerow(row)
            self._f.flush()
        except OSError as e:
            self.error = f"Event log file stopped — {e}"
            self.close()

    def close(self):
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                pass
            self._f = None

    def marks(self):
        return [r for r in self.rows if r["tag"] == "MARK"]

    def discard(self):
        """Deletes this session's file from logs/. Returns an error message, or None."""
        self.close()
        if self.path is None or not self.path.exists():
            return None
        try:
            self.path.unlink()
            return None
        except OSError as e:
            return f"Could not delete {self.path.name} — {e}"


def export_csv(rows, path, readings=None):
    """Same columns as the session file. readings: DATA rows, merged back in by time."""
    if readings:
        rows = sorted(list(rows) + list(readings), key=lambda r: r.get("utc_time", ""))
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def export_xlsx(rows, path, vehicle="", mark_cols=None, event_cols=None, title=None, readings=None):
    """Excel workbook: a 'Marks' sheet (one column per telemetry value) and an 'Events' sheet,
    plus a 'Readings' sheet when there are DATA rows (readings).
    Times are real Excel date-times, numbers are numbers. Needs openpyxl.
    mark_cols / event_cols / title: override the columns and title (VIEW RECORDINGS export
    puts the video time first)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    def when(s):
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f") if s else None

    wb = Workbook()
    # White header row (bold black text, thin line under it); every column centred except the
    # long Message text, which reads better left-aligned.
    head_font, head_fill = Font(bold=True, color="000000"), PatternFill("solid", fgColor="FFFFFF")
    head_border = Border(bottom=Side(style="thin", color="000000"))
    centre, left = Alignment(horizontal="center", vertical="center"), Alignment(horizontal="left", vertical="center")
    mark_cols = mark_cols or MARK_COLS
    event_cols = event_cols or ["local_time", "utc_offset", "utc_time", "tag", "message"]
    sheets = [("Marks", mark_cols, [r for r in rows if r.get("tag") == "MARK"]), ("Events", event_cols, rows)]
    if readings:
        sheets.append(("Readings", mark_cols, readings))
    for sheet, cols, data in sheets:
        ws = wb.active if sheet == "Marks" else wb.create_sheet(sheet)
        ws.title = sheet
        ws.append([LABELS[c] for c in cols])
        for cell in ws[1]:
            cell.font, cell.fill, cell.border = head_font, head_fill, head_border
            cell.alignment = centre
        for r in data:
            ws.append([when(r.get(c)) if c in ("local_time", "utc_time")
                       else (None if r.get(c, "") == "" else r.get(c)) for c in cols])
        for i, c in enumerate(cols, 1):
            letter = get_column_letter(i)
            if c in ("local_time", "utc_time"):
                for cell in ws[letter][1:]:
                    cell.number_format = "yyyy-mm-dd hh:mm:ss.000"
                width = 24
            elif c == "message":
                width = 90
            else:
                width = max(10, len(LABELS[c]) + 5)     # + room for the filter arrow
            ws.column_dimensions[letter].width = width
            for cell in ws[letter][1:]:
                cell.alignment = left if c == "message" else centre
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    wb.properties.title = title or f"Camosun ROV event log {vehicle}".strip()
    wb.save(path)


# ---------------------------------------------------------------------------------------
# Saved session logs (main menu > VIEW LOGS)
# ---------------------------------------------------------------------------------------
class SavedLog:
    """One CSV file in LOGS_DIR, read back. Same `rows` / `marks()` / `vehicle` / `path`
    interface as EventLogFile, so the preview table and the exports work on either."""

    def __init__(self, path):
        self.path = path
        self.started, self.vehicle, _ = filenames.parse(path.stem)
        self.rows = []          # events
        self.readings = []      # DATA rows (sensor readings, every TELEM_LOG_S)
        self.error = None
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    for k in SNAPSHOT_FIELDS:            # numbers back to numbers for Excel / alignment
                        v = r.get(k)
                        if v not in (None, "") and k not in ("heading_cardinal", "leak"):
                            try:
                                r[k] = float(v)
                            except ValueError:
                                pass
                    (self.readings if r.get("tag") == DATA_TAG else self.rows).append(r)
        except (OSError, csv.Error, UnicodeDecodeError) as e:
            self.error = f"Could not read {path.name} — {e}"

    def marks(self):
        return [r for r in self.rows if r.get("tag") == "MARK"]

    def duration(self):
        """Session length as H:MM:SS, from the first and last row (events or readings), or '--'."""
        try:
            times = [r["local_time"] for r in (self.rows[:1] + self.rows[-1:] + self.readings[:1] + self.readings[-1:])]
            a = datetime.strptime(min(times), "%Y-%m-%d %H:%M:%S.%f")
            b = datetime.strptime(max(times), "%Y-%m-%d %H:%M:%S.%f")
        except (IndexError, KeyError, ValueError):
            return "--"
        secs = max(0, round((b - a).total_seconds()))
        return f"{secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}"

    def delete(self):
        """Deletes the file. Returns an error message, or None."""
        try:
            self.path.unlink()
            return None
        except FileNotFoundError:
            return None
        except OSError as e:
            return f"Could not delete {self.path.name} — {e}"


def list_logs():
    """Every session log in LOGS_DIR, newest first (by the start time in the file name)."""
    if not LOGS_DIR.is_dir():
        return []
    return [SavedLog(p) for p in filenames.newest_first(LOGS_DIR.glob("*.csv"))]
