"""Camera recordings (console REC button) read back for the main menu's VIEW RECORDINGS page.

    list_recordings()        every recordings/*.mkv and *.mp4, newest first (start time, vehicle, size, length)
    events_for(recording)    every event logged while that file was recording, from logs/*.csv
                             (the "video_time" / "video_file" columns written by the console)
    event_rows(recording)    the same events as full log rows (all columns), for EXPORT
    readings_for(recording)  the sensor readings (DATA rows, every TELEM_LOG_S) logged while it
                             was recording, for the readout under the video
    export_mp4(rec, path)    copy the video into an .mp4 (no re-encoding; see below)
    export_mp4_readings(rec, path)  the same, with the sensor-readings box burned in (re-encoded)
    export_events(rec, path) the recording's marks, events and readings as .csv or .xlsx, with video times
"""

import csv
from datetime import datetime
from pathlib import Path

from command_center_py.logs import filenames
from command_center_py.config import LOGS_DIR, RECORDINGS_DIR

from command_center_py.video import avlib  # PyAV, loaded on first use; without it the page still lists files



def parse_clock(text):
    """'02:14' / '1:02:14' -> seconds (float), or None."""
    try:
        parts = [float(p) for p in str(text).strip().split(":")]
    except ValueError:
        return None
    if not parts or len(parts) > 3:
        return None
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def clock(seconds):
    """seconds -> 'mm:ss' (or 'h:mm:ss')."""
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def probe_length(path):
    """Length of a recording in seconds, or None. Uses the file's own duration when it was
    closed normally; after a crash (no duration written) it reads the packet times instead."""
    av = avlib.get()
    if av is None:
        return None
    try:
        with av.open(str(path)) as c:
            if c.duration:
                return c.duration / 1_000_000
            s = c.streams.video[0]
            last = None
            for pk in c.demux(s):
                if pk.pts is not None:
                    last = pk.pts
            return float(last * s.time_base) if last is not None else None
    except Exception:
        return None


# Video files VIEW RECORDINGS lists: the console's REC files (.mkv), and .mp4 files copied in
# (e.g. EXPORT... copies or other clips).
VIDEO_PATTERNS = ("*.mkv", "*.mp4")


class Recording:
    def __init__(self, path):
        self.path = path
        self.started, self.vehicle, _ = filenames.parse(path.stem)
        try:
            st = path.stat()
            self.size = st.st_size
        except OSError:
            st, self.size = None, 0
        if self.vehicle == "?":           # not a console REC name: use the file's own date and name
            self.vehicle = path.stem
            self.started = (datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                            if st is not None else "")
        self.length = probe_length(path)

    def size_text(self):
        mb = self.size / 1e6
        return f"{mb:.1f} MB" if mb >= 1 else f"{self.size / 1e3:.0f} kB"

    def delete(self):
        """Deletes the file. Returns an error message, or None."""
        try:
            self.path.unlink()
            return None
        except FileNotFoundError:
            return None
        except OSError as e:
            return f"Could not delete {self.path.name} — {e}"


def list_recordings():
    if not RECORDINGS_DIR.is_dir():
        return []
    recs = [Recording(p) for pattern in VIDEO_PATTERNS for p in RECORDINGS_DIR.glob(pattern)]
    return sorted(recs, key=lambda r: (r.started, r.path.name), reverse=True)    # newest first


def _mark_summary(r):
    bits = []
    if r.get("depth_m"):
        bits.append(f"depth {float(r['depth_m']):.1f} m")
    if r.get("heading_deg"):
        bits.append(f"heading {float(r['heading_deg']):03.0f}° {r.get('heading_cardinal', '')}".strip())
    if r.get("water_temp_c"):
        bits.append(f"water {float(r['water_temp_c']):.1f} °C")
    if r.get("leak") == "LEAK":
        bits.append("LEAK")
    return " · ".join(bits) or "operator mark"


def event_rows(recording, data=False):
    """Full log rows (dicts with every event-log column) recorded while this file was
    recording, sorted by video time. Telemetry numbers are converted back to numbers.
    data=False: events (every row but DATA); data=True: the DATA rows (readings) only."""
    from command_center_py.logs.event_log import SNAPSHOT_FIELDS
    out = []
    if not LOGS_DIR.is_dir():
        return out
    name = recording.path.name
    for log in LOGS_DIR.glob("*.csv"):
        try:
            with open(log, newline="", encoding="utf-8-sig") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    if r.get("video_file") != name or (r.get("tag") == "DATA") != data:
                        continue
                    t = parse_clock(r.get("video_time", ""))
                    if t is None:
                        continue
                    for k in SNAPSHOT_FIELDS:
                        v = r.get(k)
                        if v not in (None, "") and k not in ("heading_cardinal", "leak", "video_time", "video_file"):
                            try:
                                r[k] = float(v)
                            except ValueError:
                                pass
                    out.append((t, r.get("local_time", ""), n, r))
        except (OSError, csv.Error, UnicodeDecodeError, ValueError):
            continue
    out.sort(key=lambda x: x[:3])
    return [r for *_, r in out]


def export_mp4(recording, path, progress=None):
    """Copy a recording into an .mp4 that plays anywhere (phones, PowerPoint, Teams, browsers).
    The H.264 packets are copied as they are - no decoding or re-encoding - so it takes
    seconds and keeps full quality. Written to "<path>.part" first and renamed at the end,
    so a cancelled or failed export never leaves a half-written .mp4 behind.
    progress(fraction 0..1) is called as it goes (from the calling thread). Raises on error."""
    av = avlib.get()
    if av is None:
        raise RuntimeError("PyAV not installed — run: python -m pip install -r py_requirements.txt")
    path = Path(path)
    tmp = path.with_name(path.name + ".part")
    length = recording.length or probe_length(recording.path) or 0.0
    try:
        with av.open(str(recording.path)) as src:
            ist = src.streams.video[0]
            # faststart: the index goes at the front, so the file starts playing before it has
            # fully downloaded (Teams, browsers, phones)
            with av.open(str(tmp), mode="w", format="mp4", options={"movflags": "+faststart"}) as dst:
                ost = dst.add_stream_from_template(ist)
                last = -1.0
                for pkt in src.demux(ist):
                    if pkt.dts is None:            # flush packet at the end of the file
                        continue
                    if progress and length and pkt.pts is not None:
                        f = min(1.0, float(pkt.pts * ist.time_base) / length)
                        if f - last >= 0.001:          # every 0.1 % (shown with 1 decimal)
                            last = f
                            progress(f)
                    pkt.stream = ost
                    dst.mux(pkt)
        tmp.replace(path)                          # overwrites an existing file of that name
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if progress:
        progress(1.0)
    return path


class ExportCancelled(Exception):
    """export_mp4_readings was stopped by its cancel event (nothing is left behind)."""


def export_mp4_readings(recording, path, progress=None, cancel=None):
    """Like export_mp4, but with the sensor-readings box (video/overlay.py) burned into the
    picture, as in the VIEW RECORDINGS player. Every frame is decoded, drawn on and encoded
    again (H.264, libx264 CRF 20, preset veryfast), so it takes minutes rather than seconds and
    is very slightly softer than the plain copy. Each frame keeps its own timestamp, so the
    video's timing and the readings stay in step. Written to "<path>.part" first and renamed at
    the end. progress(fraction 0..1) is called as it goes. cancel: a threading.Event; once it
    is set the export stops, the .part file is deleted and ExportCancelled is raised.
    Raises on error."""
    from fractions import Fraction

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    from command_center_py.video import overlay

    av = avlib.get()
    if av is None:
        raise RuntimeError("PyAV not installed — run: python -m pip install -r py_requirements.txt")
    readings = readings_for(recording)
    times = [t for t, _ in readings]
    path = Path(path)
    tmp = path.with_name(path.name + ".part")
    length = recording.length or probe_length(recording.path) or 0.0
    ms = Fraction(1, 1000)                     # output timestamps in milliseconds
    try:
        with av.open(str(recording.path)) as src:
            ist = src.streams.video[0]
            ist.thread_type = "AUTO"
            tb = ist.time_base
            w, h = ist.codec_context.width, ist.codec_context.height
            fps = ist.average_rate or ist.guessed_rate or 30
            with av.open(str(tmp), mode="w", format="mp4", options={"movflags": "+faststart"}) as dst:
                ost = dst.add_stream("libx264", rate=fps, options={"crf": "20", "preset": "veryfast"})
                ost.width, ost.height, ost.pix_fmt = w, h, "yuv420p"
                ost.codec_context.time_base = ms
                last_pts, last_f = -1, -1.0
                for frame in src.decode(ist):
                    if cancel is not None and cancel.is_set():
                        raise ExportCancelled()
                    t = float(frame.pts * tb) if frame.pts is not None else (last_pts + 1) / 1000
                    # frame -> QImage (a copy we may draw on), box on top, back to a frame
                    bgra = frame.reformat(format="bgra")
                    plane = bgra.planes[0]
                    img = QImage(plane, w, h, plane.line_size, QImage.Format.Format_RGB32).copy()
                    p = QPainter(img)
                    overlay.draw_readings(p, QRectF(0, 0, w, h), overlay.reading_at(readings, times, t),
                                          overlay.EXPORT_TEXT)
                    p.end()
                    out = av.VideoFrame(w, h, "bgra")
                    oplane, bpl = out.planes[0], img.bytesPerLine()
                    data = bytes(img.constBits())
                    if oplane.line_size == bpl:
                        oplane.update(data)
                    else:                          # FFmpeg pads its rows: copy row by row
                        pad = bytes(oplane.line_size - bpl)
                        oplane.update(b"".join(data[y * bpl:(y + 1) * bpl] + pad for y in range(h)))
                    pts = max(round(t * 1000), last_pts + 1)   # strictly increasing for MP4
                    out.pts, out.time_base, last_pts = pts, ms, pts
                    for pkt in ost.encode(out):
                        dst.mux(pkt)
                    if progress and length:
                        f = min(1.0, t / length)
                        if f - last_f >= 0.001:        # every 0.1 % (shown with 1 decimal)
                            last_f = f
                            progress(f)
                for pkt in ost.encode():               # flush the encoder
                    dst.mux(pkt)
        tmp.replace(path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if progress:
        progress(1.0)
    return path

def export_events(recording, path):
    """The recording's marks, events and readings with their video times, as .csv or .xlsx
    (by the extension), like a session-log export: Excel gets Marks, Events and Readings sheets,
    CSV every row in time order. Same columns as the session log, with VIDEO TIME first.
    Returns (number of events, number of readings)."""
    from command_center_py.logs.event_log import FIELDS, MARK_COLS, export_xlsx
    rows = event_rows(recording)
    readings = event_rows(recording, data=True)
    lead = ["video_time"]
    if str(path).lower().endswith(".xlsx"):
        export_xlsx(rows, str(path), recording.vehicle,
                    mark_cols=lead + [c for c in MARK_COLS if c not in ("video_time", "video_file")],
                    event_cols=lead + ["local_time", "utc_offset", "utc_time", "tag", "message"],
                    title=f"Camosun ROV recording data {recording.path.name}", readings=readings)
    else:
        cols = lead + [c for c in FIELDS if c not in ("video_time", "video_file")]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:   # BOM: Excel shows ° and — right
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(sorted(rows + readings, key=lambda r: r.get("utc_time", "")))
    return len(rows), len(readings)


def events_for(recording):
    """[(seconds, local_time, tag, text)] for every log row whose video_file is this recording,
    by video time. MARK rows get a short telemetry summary; other rows their message."""
    out = []
    if not LOGS_DIR.is_dir():
        return out
    name = recording.path.name
    for log in LOGS_DIR.glob("*.csv"):
        try:
            with open(log, newline="", encoding="utf-8-sig") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    if r.get("video_file") != name or r.get("tag") == "DATA":   # events only
                        continue
                    t = parse_clock(r.get("video_time", ""))
                    if t is None:
                        continue
                    tag = r.get("tag", "")
                    text = _mark_summary(r) if tag == "MARK" else r.get("message", "")
                    out.append((t, r.get("local_time", ""), n, tag, text))
        except (OSError, csv.Error, UnicodeDecodeError, ValueError):
            continue
    out.sort()                                  # by video time, then log time, then file order
    return [(t, local[11:19], tag, text) for t, local, _, tag, text in out]


def readings_for(recording):
    """[(seconds, row)] for every DATA row (sensor readings) logged while this file was
    recording, by video time. Numbers are converted back to numbers; empty values are None.
    Empty for recordings made before readings were logged (v2.2.0)."""
    num = ("depth_m", "rel_depth_m", "pressure_kpa", "water_temp_c", "internal_temp_c",
           "roll_deg", "pitch_deg", "yaw_deg", "heading_deg", "battery_v", "camera_tilt_deg", "gain_pct")
    out = []
    if not LOGS_DIR.is_dir():
        return out
    name = recording.path.name
    for log in LOGS_DIR.glob("*.csv"):
        try:
            with open(log, newline="", encoding="utf-8-sig") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    if r.get("tag") != "DATA" or r.get("video_file") != name:
                        continue
                    t = parse_clock(r.get("video_time", ""))
                    if t is None:
                        continue
                    for k in num:
                        try:
                            r[k] = float(r[k]) if r.get(k) not in (None, "") else None
                        except ValueError:
                            r[k] = None
                    out.append((t, r.get("local_time", ""), n, r))
        except (OSError, csv.Error, UnicodeDecodeError, ValueError):
            continue
    out.sort(key=lambda x: x[:3])
    return [(t, r) for t, _, _, r in out]

