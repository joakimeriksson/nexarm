#!/usr/bin/env python3
"""NexArm (ESP32 version) web control — serial bridge + tiny HTTP server.

Usage:  python3 server.py [--port PORT] [--camera auto|off|N|/dev/videoN] [--http 8000] [--host 127.0.0.1]
        (PORT is auto-detected: CH340 on Linux /dev/ttyUSB*, macOS /dev/cu.wchusbserial*)
Then open http://localhost:8000

Safety:
- Servo writes set a low speed and acceleration first (adjustable, never 0).
- Coordinate moves take 0.5-10 s (default 1-2.5 s); targets and servo
  positions are range-checked here on the server, not only in the page.
- "Release torque" (cmd 98) is accepted whenever the serial port is open.
- The camera view (optional, needs OpenCV) is covered by the same checks.
- Only requests from this machine's own page are accepted (Host/Origin check,
  JSON only). With --host other than localhost, a token printed at start-up
  is required.

Sources:
- Frame format, 0x01/0x02/0x08/0x09/0x0B, servo register 0x2A: Hiwonder wiki,
  NexArm ESP32 version, section 3.3 "Serial Protocol Analysis"
  https://wiki.hiwonder.com/projects/NexArm/en/esp32-version/docs/3_Motion_Control.html
- Torque (cmd 98), acceleration register 41 (0x29), goal speed register 46
  (0x2E) and their ranges: Hiwonder's LeRobot driver
  https://github.com/Hiwonder/lerobot-nexarm/blob/main/src/lerobot/motors/nexarm/nexarm.py
- Marked "measured": seen on our arm, controller firmware ESP32 1.0.0 /
  AT32 1.0.2 (read with cmd 0x01; the page shows it).
"""
import argparse
import glob
import json
import math
import os
import secrets
import struct
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import serial
from serial.tools import list_ports

try:  # optional: live camera view needs OpenCV (pip install opencv-python)
    import cv2
except ImportError:
    cv2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD = 0xFF
CMD_TORQUE = 98          # all servos on/off (lerobot-nexarm nexarm.py: CMD_TORQUE)
REG_ACC = 0x29           # servo acceleration, 1 byte, 0-254 (nexarm.py: REG_ACC, write_motion_params)
REG_GOAL_POS = 0x2A      # servo goal position, u16 (wiki 3.3; nexarm.py: REG_GOAL_POS)
REG_GOAL_SPEED = 0x2E    # servo goal speed, u16, 0-3400 raw units/s (nexarm.py: REG_GOAL_SPEED)
DEFAULT_SPEED = 300      # slow: 300/4096 turn/s, about 26 deg/s (measured: speed 150 -> 147 counts/s)
DEFAULT_ACC = 20

# Server-side limits. Conservative guesses around the home pose, NOT tested
# against the arm's hard stops; widen with care.
SERVO_LIMITS = {1: (800, 3300), 2: (1800, 3300), 3: (800, 2200),
                4: (1300, 2800), 5: (800, 3300), 6: (1100, 2100)}
COORD_LIMITS = {"x": (-350, 350), "y": (-350, 350), "z": (20, 330),
                "pitch": (-90, 90), "roll": (-180, 180), "claw": (-90, 90)}
MOVE_MS = (500, 10000)
# A coordinate move never runs faster than this, however small "ms" is: the
# minimum time grows with the distance from the measured pose (and from the
# last target while the arm may still be moving there). A guess, not measured.
MS_PER_MM = 10          # at most 100 mm/s
MS_PER_DEG = 10         # at most 100 deg/s for pitch, roll and claw
MS_POSE_UNKNOWN = 3000  # minimum when no pose has been seen yet
STOP_MAX_AGE = 0.5      # s; Stop refuses an older pose. Status frames come "several times
                        # per second" (NEXARM.md, measured); raise this if the arm's rate is lower.
TARGET_RECENT = 10.5    # s a coordinate target counts as possibly still moving (MOVE_MS cap + 0.5)
SPEED_MAX = 1500        # servo speed / acceleration caps, the same as the page's sliders
ACC_MAX = 120
PACKET_GAP = 0.02        # seconds between packets (measured, see Arm.send)


def pkt(id_, cmd, params=b""):
    body = bytes([id_, 2 + len(params), cmd]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


# Sanity checks against the wiki's example packets (section 3.3)
assert pkt(BOARD, 0x02).hex() == "ffffff0202fc"
assert pkt(1, 0x03, bytes([0x2A]) + struct.pack("<H", 2048)).hex() == "ffff0105032a0008c4"
assert pkt(BOARD, 0x08, struct.pack("<6hH", 0, 200, 100, 200, 0, 0, 1000)).hex() == \
    "ffffff10080000c8006400c80000000000e80309"
assert pkt(BOARD, 0x09, struct.pack("<IIHH", 100, 100, 2, 2000)).hex() == \
    "ffffff0e0964000000640000000200d00748"


def _num(v, name):
    v = float(v)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError(f"{name} is not a number")
    return v


class Arm:
    def __init__(self, port):
        self.port = port
        self.ser = None
        self.lock = threading.Lock()
        self.state = {"connected": False, "pose": None, "servos": None,
                      "status_t": 0.0, "battery_mV": None, "bt_mode": None,
                      "firmware": None, "speed": DEFAULT_SPEED, "acc": DEFAULT_ACC}
        self.log = deque(maxlen=200)
        self.boot_pose = None  # servo + coordinate pose seen right after boot
        self.target, self.target_t = None, 0.0  # last commanded coordinate pose
        self.opened_once = False
        self.last_tx = 0.0
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._battery_poll, daemon=True).start()

    # ---------- serial I/O ----------
    def _open(self):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = self.port, 1_000_000, 0.1
        s.dtr = False
        s.rts = False
        s.open()  # measured: this resets the ESP32; it answers about 8 s later
        self.ser = s
        self.state["connected"] = True
        what = "reopened" if self.opened_once else "opened"
        self.opened_once = True
        self._addlog(f"[web] {what} {self.port}; this reboots the arm (~8 s)")

    def send(self, data):
        # Measured on our arm: packets sent back to back are sometimes dropped (the
        # third of acc+speed+position was lost in 1 of 4 moves, repeatedly in a
        # row via the server); with >= 20 ms between packets 8 of 8 arrived.
        with self.lock:
            if not self.ser:
                raise RuntimeError("serial port not open")
            wait = self.last_tx + PACKET_GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            self.ser.write(data)
            self.ser.flush()
            self.last_tx = time.time()

    def close(self):
        with self.lock:
            if self.ser:
                try:
                    self.ser.close()
                except Exception:
                    pass

    def _addlog(self, line):
        self.log.append(f"{time.strftime('%H:%M:%S')} {line}")

    def _reader(self):
        buf = bytearray()
        text = bytearray()
        while True:
            if self.ser is None:
                try:
                    self._open()
                except Exception as e:
                    self.state["connected"] = False
                    self._addlog(f"[web] cannot open {self.port}: {e}")
                    time.sleep(3)
                    continue
            try:
                chunk = self.ser.read(4096)
            except Exception as e:
                self._addlog(f"[web] serial error: {e}; will reopen the port, which reboots the arm")
                self.state["connected"] = False
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.ser = None
                time.sleep(2)
                continue
            buf += chunk
            i = 0
            while i < len(buf):
                if buf[i] == 0xFF and i + 1 < len(buf) and buf[i + 1] == 0xFF:
                    if i + 4 > len(buf):
                        break  # need more bytes
                    ln = buf[i + 3]
                    end = i + 4 + ln
                    if 2 <= ln <= 64:
                        if end > len(buf):
                            break
                        frame = bytes(buf[i:end])
                        if ((~sum(frame[2:-1])) & 0xFF) == frame[-1]:
                            self._frame(frame)
                            i = end
                            continue
                text.append(buf[i])
                i += 1
            del buf[:i]
            # flush text lines
            while True:
                j = text.find(b"\n")
                if j < 0:
                    if len(text) > 500:
                        text.clear()
                    break
                line = bytes(text[:j]).strip()
                del text[:j + 1]
                printable = sum(32 <= c < 127 for c in line)
                if line and printable > 0.8 * len(line):
                    s = line.decode("ascii", "replace")
                    self._addlog(s)
                    if "current_bt_mode=" in s:
                        self.state["bt_mode"] = s.split("(")[-1].rstrip(")")

    def _frame(self, f):
        id_, cmd, p = f[2], f[4], f[5:-1]
        if id_ == BOARD and cmd == 0x0B and len(p) == 24:
            # Measured: unasked status frame, 12 x int16 = X, Y, Z (mm), pitch (0.1 deg),
            # roll, claw, servo 1-6 positions. Wiki 3.3 documents only the X/Y/Z part.
            v = [int.from_bytes(p[2 * k:2 * k + 2], "little", signed=True) for k in range(12)]
            pose = {"x": v[0], "y": v[1], "z": v[2], "pitch": v[3] / 10, "roll": v[4], "claw": v[5]}
            self.state.update(pose=pose, servos=v[6:12], status_t=time.time())
            if self.boot_pose is None:
                self.boot_pose = {"pose": pose, "servos": v[6:12]}
                self._addlog(f"[web] arm ready; home pose recorded: {pose}")
                try:
                    self.send(pkt(BOARD, 0x01))  # ask for firmware version
                except Exception:
                    pass
        elif id_ == BOARD and cmd == 0x01 and len(p) in (3, 6):
            # Wiki 3.3 documents 3 bytes; measured on our arm: 6 bytes, ESP32 then AT32
            # version (reply ff ff ff 08 01 01 00 00 01 00 02 = ESP32 1.0.0, AT32 1.0.2).
            v = [".".join(str(b) for b in p[k:k + 3]) for k in range(0, len(p), 3)]
            self.state["firmware"] = v[0] if len(v) == 1 else f"ESP32 {v[0]} / AT32 {v[1]}"
            self._addlog(f"[web] controller firmware {self.state['firmware']}")
        elif id_ == BOARD and cmd == 0x02 and len(p) == 2:
            mv = int.from_bytes(p, "little")
            if mv > 0:
                self.state["battery_mV"] = mv
        elif cmd != 0x0B:
            self._addlog(f"[frame] {f.hex(' ')}")

    def _battery_poll(self):
        while True:
            time.sleep(5)
            if self.ready():
                try:
                    self.send(pkt(BOARD, 0x02))
                except Exception:
                    pass

    def ready(self):
        return self.state["connected"] and time.time() - self.state["status_t"] < 2.0

    # ---------- high-level commands ----------
    def servo(self, sid, pos):
        sid, pos = int(sid), int(pos)
        if sid not in SERVO_LIMITS:
            raise ValueError("servo id must be 1..6")
        lo, hi = SERVO_LIMITS[sid]
        pos = max(lo, min(hi, pos))
        self.target = None  # coordinate target no longer valid
        # Set acceleration and speed before each position write so the move is slow.
        self.send(pkt(sid, 0x03, bytes([REG_ACC, self.state["acc"]])))
        self.send(pkt(sid, 0x03, bytes([REG_GOAL_SPEED]) + struct.pack("<H", self.state["speed"])))
        self.send(pkt(sid, 0x03, bytes([REG_GOAL_POS]) + struct.pack("<H", pos)))

    def set_motion(self, speed=None, acc=None):
        if speed is not None:
            self.state["speed"] = max(1, min(SPEED_MAX, int(_num(speed, "speed"))))  # never 0 (= unlimited)
        if acc is not None:
            self.state["acc"] = max(1, min(ACC_MAX, int(_num(acc, "acc"))))          # never 0 (= no ramp)

    def torque(self, on):
        self.target = None
        self.send(pkt(BOARD, CMD_TORQUE, bytes([1 if on else 0])))

    def incr(self, dx=0, dy=0, dz=0, dpitch=0, droll=0, dclaw=0, ms=1000):
        # Steps are absolute moves (0x08) from the last target. Measured: the relative
        # move (0x32, wiki order dX, dY, dZ, ...) moves X and Y as documented, but
        # dZ = +-10 changed Z by 0-1 mm and only tilted the wrist, so it is not used.
        # The last target is reused for quick repeated presses so small tracking
        # errors don't accumulate; otherwise start from the measured pose.
        if self.target and time.time() - self.target_t < 3.0:
            base = dict(self.target)
        elif self.state["pose"]:
            base = dict(self.state["pose"])
        else:
            raise RuntimeError("pose unknown")
        for k, d in (("x", dx), ("y", dy), ("z", dz), ("pitch", dpitch), ("roll", droll), ("claw", dclaw)):
            base[k] += _num(d, "d" + k)
        self.goto(ms=ms, **base)

    def goto(self, x, y, z, pitch=0.0, roll=0, claw=0, ms=2000):
        # 0x08 args: pitch (int16, 0.1 deg), X, Y, Z (mm), roll, claw (int16), time (u16 ms).
        # Order from the wiki 3.3 example (asserted above); pitch unit measured on our arm.
        t = {"x": x, "y": y, "z": z, "pitch": pitch, "roll": roll, "claw": claw}
        for k, v in t.items():
            t[k] = _num(v, k)
            lo, hi = COORD_LIMITS[k]
            if not lo <= t[k] <= hi:
                raise ValueError(f"{k}={t[k]:g} outside {lo}..{hi}")
        ms = int(max(self.min_ms(t), min(MOVE_MS[1], _num(ms, "ms"))))
        r = {k: int(round(v)) for k, v in t.items()}
        self.send(pkt(BOARD, 0x08, struct.pack("<6hH", int(round(t["pitch"] * 10)), r["x"], r["y"],
                                               r["z"], r["roll"], r["claw"], ms)))
        self.target, self.target_t = t, time.time()

    def min_ms(self, t):
        """Shortest allowed time for a move to target t (see MS_PER_MM)."""
        refs = [r for r in (self.state["pose"],
                            self.target if self.target and time.time() - self.target_t < TARGET_RECENT else None) if r]
        if not refs:
            return MS_POSE_UNKNOWN
        need = 0.0
        for r in refs:
            mm = math.dist((t["x"], t["y"], t["z"]), (r["x"], r["y"], r["z"]))
            deg = max(abs(t[k] - r[k]) for k in ("pitch", "roll", "claw"))
            need = max(need, mm * MS_PER_MM, deg * MS_PER_DEG)
        # Roll is compared linearly (180 -> -180 counts as 360 deg): conservative.
        # Capped at MOVE_MS[1]: the longest diagonal in COORD_LIMITS (~1040 mm) then
        # runs at ~104 mm/s, slightly above MS_PER_MM.
        return int(min(MOVE_MS[1], max(MOVE_MS[0], need)))

    def stop(self):
        """Hold the arm where it is now. Unlike a torque release it doesn't make the
        arm go limp; it doesn't change torque either, so after a release use Torque
        on. After a recent coordinate move (goto, steps and Home all go through
        goto) the board may still be interpolating, so send one absolute move (0x08)
        to the measured pose in the shortest allowed time; otherwise set each
        servo's goal to its measured position. The target is where the arm is, so
        it is deliberately not clamped to the limits (that would move it).
        Needs a fresh status frame: an old pose could mean a fast jump back.
        Assumptions, not yet checked on the arm: a new 0x08 replaces a move the
        board is still interpolating, and a goal-position write alone holds a
        servo. The reported pose lags by up to one status frame, so the arm may
        step back slightly."""
        pose, servos = self.state["pose"], self.state["servos"]
        if not pose or not servos:
            raise RuntimeError("pose unknown")
        age = time.time() - self.state["status_t"]
        if age > STOP_MAX_AGE:
            raise RuntimeError(f"no fresh pose ({age:.1f} s old): not stopping blind; "
                               "use Release torque if the arm must stop")
        if self.target and time.time() - self.target_t < TARGET_RECENT:
            r = {k: int(round(pose[k])) for k in ("x", "y", "z", "roll", "claw")}
            self.send(pkt(BOARD, 0x08, struct.pack("<6hH", int(round(pose["pitch"] * 10)), r["x"], r["y"],
                                                   r["z"], r["roll"], r["claw"], MOVE_MS[0])))
        else:
            # Goal writes only, no acc/speed first: the goal is where the servo
            # already is, so its speed setting hardly matters, and 6 packets
            # (~120 ms) stop sooner than 18.
            for sid, pos in zip(range(1, 7), servos):
                self.send(pkt(sid, 0x03, bytes([REG_GOAL_POS]) + struct.pack("<H", pos)))
        self.target = None

    def home(self, ms=2500):
        if not self.boot_pose:
            raise RuntimeError("home pose not known yet")
        p = self.boot_pose["pose"]
        self.goto(p["x"], p["y"], p["z"], p["pitch"], p["roll"], p["claw"], ms)

    def beep(self):
        # 100 ms on, 100 ms off, 1 cycle, 2000 Hz
        self.send(pkt(BOARD, 0x09, struct.pack("<IIHH", 100, 100, 1, 2000)))


class Camera:
    """Grabs frames from a USB camera in a thread and keeps the latest JPEG.

    Opens the camera only while someone is viewing (plus about 5 s), and
    reopens it after an unplug.
    """

    def __init__(self, spec):
        self.spec = spec              # "auto" (Linux only), an index, or a /dev/video path
        self.device = None
        self.jpeg, self.seq, self.frame_t = None, 0, 0.0
        self.error = None
        self.viewers_t = 0.0
        self.cond = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    @staticmethod
    def find():
        """Best effort (Linux): the first capture device whose name does not look
        like a built-in laptop camera. A USB webcam with another name can still
        be picked; pass --camera to choose explicitly."""
        for d in sorted(glob.glob("/sys/class/video4linux/video*"),
                        key=lambda x: int(x.rsplit("video", 1)[1])):
            try:
                with open(d + "/name") as fh:
                    name = fh.read().strip()
                with open(d + "/index") as fh:
                    index = fh.read().strip()
            except OSError:
                continue
            if index == "0" and not any(k in name.lower() for k in ("integrated", "built-in", "facetime")):
                return "/dev/" + os.path.basename(d)
        return None

    def _open(self):
        dev = self.spec
        if dev == "auto":
            dev = self.find()
            if dev is None:
                raise RuntimeError("no USB camera found")
        elif str(dev).isdigit():
            dev = int(dev)
        api = cv2.CAP_V4L2 if sys.platform.startswith("linux") else cv2.CAP_ANY
        cap = cv2.VideoCapture(dev, api)
        if not cap.isOpened():
            raise RuntimeError(f"cannot open camera {dev}")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.device = dev
        return cap

    def _run(self):
        cap = None
        while True:
            if time.time() - self.viewers_t > 5:   # nobody watching: release the camera
                if cap is not None:
                    cap.release()
                    cap = None
                time.sleep(0.2)
                continue
            if cap is None:
                try:
                    cap = self._open()
                    self.error = None
                except Exception as e:
                    self.error = str(e)
                    time.sleep(2)
                    continue
            ok, frame = cap.read()
            if not ok:
                self.error = "camera read failed (unplugged?)"
                cap.release()
                cap = None
                time.sleep(1)
                continue
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                with self.cond:
                    self.jpeg, self.seq, self.frame_t = buf.tobytes(), self.seq + 1, time.time()
                    self.cond.notify_all()

    def frames(self, give_up=10.0):
        """Yield JPEG frames for an MJPEG client. Without new frames the last one
        is re-sent once a second as a keep-alive, so a closed connection raises;
        after `give_up` seconds without a new frame the stream ends."""
        last, last_new = -1, time.time()
        while time.time() - last_new < give_up:
            self.viewers_t = time.time()
            with self.cond:
                self.cond.wait_for(lambda: self.seq != last and self.jpeg is not None, timeout=1.0)
                if self.jpeg is None:
                    continue
                if self.seq != last:
                    last, last_new = self.seq, time.time()
                data = self.jpeg
            yield data

    def snapshot(self, timeout=3.0):
        """Latest JPEG (waits for the first frame after the camera opens)."""
        self.viewers_t = time.time()
        with self.cond:
            self.cond.wait_for(lambda: self.jpeg is not None and time.time() - self.frame_t < 1.0,
                               timeout=timeout)
            fresh = self.jpeg is not None and time.time() - self.frame_t < 1.0
            return self.jpeg if fresh else None

    def status(self):
        return {"enabled": True, "device": str(self.device) if self.device is not None else None,
                "error": self.error}


ARM: Arm = None
CAM: Camera = None
HTTP_PORT = 8000
TOKEN = None  # set when serving beyond localhost


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self):
        """Block other websites (cross-site requests, DNS rebinding) and, beyond
        localhost, anyone without the start-up token."""
        # A cross-site <img src=.../camera.jpg> sends no Origin, but browsers mark it
        # with Sec-Fetch-Site; "same-site" would include other ports on localhost.
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return False
        if TOKEN is not None:
            q = parse_qs(urlsplit(self.path).query)
            given = self.headers.get("X-Token") or (q.get("token") or [""])[0]
            if not secrets.compare_digest(given, TOKEN):
                return False
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            return origin is None or origin == f"http://{host}"
        local = {f"{h}:{HTTP_PORT}" for h in ("localhost", "127.0.0.1", "[::1]")}
        if self.headers.get("Host") not in local:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in local}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):  # static page, no arm access
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif not self._allowed():
            self._json({"error": "forbidden"}, 403)
        elif path == "/camera.jpg":
            if CAM is None:
                return self._json({"error": "camera disabled"}, 404)
            jpg = CAM.snapshot()
            if jpg is None:
                return self._json({"error": CAM.error or "no picture yet"}, 503)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)
        elif path == "/camera.mjpg":  # for other clients; the page uses /camera.jpg
            if CAM is None:
                return self._json({"error": "camera disabled"}, 404)
            # Probe first (this switches the camera on and waits up to 3 s for a frame),
            # so a camera that delivers nothing gets a 503, not a silent stream.
            if CAM.snapshot() is None:
                return self._json({"error": CAM.error or "no picture yet"}, 503)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                for jpg in CAM.frames():
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                     + f"Content-Length: {len(jpg)}\r\n\r\n".encode() + jpg + b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass  # viewer closed the connection
        elif path == "/api/state":
            st = dict(ARM.state)
            st["ready"] = ARM.ready()
            st["home"] = ARM.boot_pose
            st["log"] = list(ARM.log)[-60:]
            st["camera"] = CAM.status() if CAM else {"enabled": False}
            st["limits"] = {"servo": SERVO_LIMITS, "coord": COORD_LIMITS, "ms": MOVE_MS,
                           "speed": SPEED_MAX, "acc": ACC_MAX, "ms_per_mm": MS_PER_MM}
            self._json(st)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/cmd":
            return self._json({"error": "not found"}, 404)
        if not self._allowed():
            return self._json({"ok": False, "error": "forbidden"}, 403)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._json({"ok": False, "error": "Content-Type must be application/json"}, 415)
        try:
            n = int(self.headers.get("Content-Length", 0))
            c = json.loads(self.rfile.read(n) or b"{}")
            t = c.pop("type")
            if t == "torque":
                # Emergency release must work even if the status stream has stalled.
                if not ARM.state["connected"]:
                    raise RuntimeError("serial port not open")
            elif t != "motion" and not ARM.ready():
                raise RuntimeError("arm not ready (booting or disconnected)")
            if t == "servo":
                ARM.servo(c["id"], c["pos"])
            elif t == "incr":
                ARM.incr(**c)
            elif t == "goto":
                ARM.goto(**c)
            elif t == "home":
                ARM.home()
            elif t == "stop":
                ARM.stop()
            elif t == "beep":
                ARM.beep()
            elif t == "torque":
                ARM.torque(bool(c["on"]))
            elif t == "motion":
                ARM.set_motion(c.get("speed"), c.get("acc"))
            else:
                raise ValueError(f"unknown command {t}")
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)


def find_port():
    """Pick the arm's USB serial port (CH340/CH341, VID 0x1A86), else a likely name."""
    ports = list(list_ports.comports())
    for p in ports:
        if p.vid == 0x1A86:
            return p.device.replace("/dev/tty.", "/dev/cu.")  # macOS: use the cu. device
    for p in ports:
        if any(k in p.device for k in ("ttyUSB", "wchusbserial", "usbserial", "usbmodem")):
            return p.device
    raise SystemExit("No USB serial port found. Is the arm plugged in and powered? "
                     "Pass --port explicitly.")


def main():
    global ARM, CAM, HTTP_PORT, TOKEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None, help="serial port (default: auto-detect)")
    ap.add_argument("--camera", default="auto",
                    help="auto (Linux: first USB camera that isn't built in, best effort; "
                         "other systems: off), off, an index, or /dev/videoN")
    ap.add_argument("--http", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1",
                    help="use 0.0.0.0 to allow phones/tablets on the LAN; a token printed at "
                         "start-up is then required, and anyone with it can move the arm and see the camera")
    a = ap.parse_args()
    HTTP_PORT = a.http
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        TOKEN = secrets.token_urlsafe(12)
    try:  # bind the web port first, so a failed start doesn't reset the arm
        srv = ThreadingHTTPServer((a.host, a.http), Handler)
    except OSError as e:
        raise SystemExit(f"Cannot use port {a.http} ({e.strerror}). Is the server already "
                         f"running? Stop it, or start with --http 8001.")
    if a.camera != "off":
        if cv2 is None:
            print("Camera view off: OpenCV not installed (pip install opencv-python).")
        elif a.camera == "auto" and not sys.platform.startswith("linux"):
            # On macOS index 0 is usually the built-in FaceTime camera: never pick it silently.
            print("Camera view off: pass --camera N to choose a camera (on macOS 0 is "
                  "usually the built-in one, so try --camera 1).")
        else:
            CAM = Camera(a.camera)
    ARM = Arm(a.port or find_port())
    if TOKEN:
        print(f"NexArm web control on port {a.http} (serial {ARM.port}).\n"
              f"Open http://<this computer's address>:{a.http}/?token={TOKEN}")
    else:
        print(f"NexArm web control on http://localhost:{a.http}  (serial {ARM.port})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. The arm keeps its last state (torque stays as it was).")
        ARM.close()
        # Skip interpreter teardown: OpenCV can abort while its capture thread is running.
        os._exit(0)


if __name__ == "__main__":
    main()
