"""Tuning constants for the topside console - adjust these on the bench."""

import os
import sys
from pathlib import Path

APP_VERSION = "2.3.0"
APP_BUILD = "2026-12-14"   # build date, YYYY-MM-DD, shown on the main menu and ABOUT

# Main menu ABOUT card
REPO_URL = "https://github.com/Thomas1B/CamosunROV_CommandCentre"

# Defaults shown in the main menu's CONNECT VEHICLE dialog
DEFAULT_VEHICLE_NAME = "ROV-01"
PI_HOST = "192.168.2.2"
CMD_PORT = 5600
TELEM_PORT = 5601
VIDEO_PORT = 5602        # camera stream from the Pi (camera_stream.py), H.264 in MPEG-TS over UDP
VIDEO_STALE_S = 1.5      # no new video frame for this long -> show "VIDEO LOST" over the last frame
AUTO_RECORD = True       # start REC by itself when the camera stream first arrives in a console session.
                         # Once per session: if the pilot stops REC it stays stopped (REC starts it again).
RATE_HZ = 50
CONNECT_TIMEOUT_S = 5.0  # CONNECT waits this long for telemetry from the Pi before giving up

# True when running as the packaged .exe (PyInstaller sets sys.frozen), False when run with
# "py rov_console.py" from a terminal. The .exe has no terminal window.
FROZEN = getattr(sys, "frozen", False)

# Program files (LICENSE, default profiles): the repo root, or _internal\ in the .exe.
APP_DIR = Path(__file__).resolve().parent.parent
# User data, for the .exe and from source alike: Public Documents, shared by everyone on the
# laptop and kept when the program folder is replaced by a new release.
DATA_DIR = Path(os.environ.get("PUBLIC") or r"C:\Users\Public") / "Documents" / "CamosunROV_Data"
PROFILES_DIR = DATA_DIR / "vehicle_profiles"                 # one JSON file per vehicle
LOGS_DIR = DATA_DIR / "logs"                                 # one CSV file per console session
RECORDINGS_DIR = DATA_DIR / "recordings"                     # one .mkv per REC recording
CONTROLLER_PROFILES_DIR = DATA_DIR / "controller_profiles"   # one JSON file per calibration

# Button labels the console and menu start with: "ds3" or "xbox". The pilot can switch with
# the DUALSHOCK 3 / XBOX toggle above STICK INPUT in the console. (Not auto-detected: with the
# DsHidMini driver a DS3 can report itself as an "Xbox" pad.)
CONTROLLER_LAYOUT = "ds3"

DEADZONE = 0.20          # stick deadzone - Josh's DS3 rests at up to ~0.17 on A1/A2
EXPO = 0.30              # 0 = linear, 1 = full cubic (finer control near centre)
GAIN_STEPS = tuple(range(10, 101, 5))       # thrust gain, % : 10, 15, 20 ... 100 (L1 / R1, hold to repeat)
DEFAULT_GAIN_INDEX = GAIN_STEPS.index(15)   # start at 15 %
TRIGGER_DEADZONE = 0.06  # L2/R2 rest noise
TILT_MIN, TILT_MAX = -45, 45   # camera servo limits in degrees - match SERVO_MIN/MAX_ANGLE_DC on the STM32 (measured servo travel)
TILT_STEP = 5
ARM_HOLD_S = 1.0
ZERO_HOLD_S = 5.0        # hold CROSS / A (or the ZERO chip) this long to zero depth - the depth readings
                         # during the hold are averaged and used as the zero (display only, see ui/console/main_window.py)
ZERO_CLEAR_HOLD_S = 1.0  # hold CROSS / A this long to clear the zero (a click on REL clears at once)
MARK_REPEAT_S = 1.0      # SQUARE / X held: one more operator mark every this many seconds
TELEM_LOG_S = 1.0        # while telemetry is coming in, save the sensor readings to the session log
                         # this often, as "DATA" rows (VIEW LOGS > READINGS, VIEW RECORDINGS readout)
LINK_TIMEOUT_S = 1.0
# Bar30 reference values - defaults for the CONNECT dialog (same as the STM32 firmware #defines).
# The console sends them to the Pi, which passes them to the STM32. See vehicle/reference.py.
SURFACE_PRESSURE_HPA = 1013.25   # surface barometric pressure reference, hPa (= mbar)
WATER_DENSITY = 1000.0           # kg/m^3: 1000 fresh water, ~1025 sea water
SECOND_ORDER_CAL = True          # Bar30 second-order pressure calibration for water below 20 C
REF_RESEND_S = 1.0               # resend the reference values this often until the Pi acknowledges them

# DEMO MODE extras
DEMO_SIM_PAD = True          # no controller plugged in -> a simulated one drives the demo vehicle
DEMO_PACKET_LOSS = True      # the demo link drops a short burst of command packets every 6-15 s

LOSS_PRINT_S = 10        # print lost-packet count to the terminal every this many seconds
RECOVER_PULSE_S = 0.5       # after a leak: how long the recover bit is sent (the STM32 acts on its 0 -> 1 edge)
RECOVER_TIMEOUT_S = 1.0     # report "refused" if the leak shutdown hasn't cleared by then. The STM32's
                            # telemetry 'leak' is its LATCHED shutdown flag (not the live sensor), so a wet
                            # sensor can only be told apart by the shutdown staying set after a recover
REQUIRE_LINK_TO_ARM = True   # set False to bench-test before telemetry exists

# Internal (electronics enclosure) temperature, degC. Above WARN the INTERNAL TEMP card turns
# amber and the event log warns once; it only warns again after dropping below CLEAR (the gap
# stops repeat warnings while the reading hovers around the limit).
INTERNAL_TEMP_WARN_C = 45.0
INTERNAL_TEMP_CLEAR_C = 43.0

# BATTERY bar in the console (4S Li-ion): empty at BATT_EMPTY_V, full at BATT_FULL_V. The voltage
# number is always shown, also outside this range.
BATT_EMPTY_V = 12.0
BATT_FULL_V = 16.8

# Thruster mix: (name, role, group, (surge, sway, heave, yaw))
#   surge = left stick Y, sway = left stick X, heave = R2 - L2, yaw = right stick X
#   surge + is forward, sway + is right (starboard), heave + is up, yaw + is nose-right
# Group "H" and "V" are normalised separately so full surge doesn't steal heave.
#
# Matches ROV_Thruster_Layout.pdf. At positive thrust each thruster pushes the ROV:
#   T1 front left .. back and to port         T2 front right .. back and to starboard
#   T4 back left ... back and to starboard    T3 back right ... back and to port
#   T5 front, T6 back (vertical) .. up
# Each value is +1 if positive thrust from that thruster helps the motion, -1 if it
# works against it. All four horizontals push backwards, so surge is -1 on all of them.
# !! VERIFY ON THE BENCH WITH PROPS OFF. If a thruster pushes the wrong way, fix it in
# !! hardware (swap any 2 of its 3 motor wires) rather than here, so this keeps matching the PDF.
THRUSTERS = [
    ("T1", "Front Left",     "H", (-1, -1, 0, -1)),
    ("T2", "Front Right",    "H", (-1,  1, 0,  1)),
    ("T3", "Back Right",     "H", (-1, -1, 0,  1)),
    ("T4", "Back Left",      "H", (-1,  1, 0, -1)),
    ("T5", "Front Vertical", "V", ( 0,  0, 1,  0)),
    ("T6", "Back Vertical",  "V", ( 0,  0, 1,  0)),
]