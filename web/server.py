#!/usr/bin/env python3
"""NexArm (ESP32 version) web control — serial bridge + tiny HTTP server.

Usage:  python3 server.py [--port PORT] [--camera auto|off|N|/dev/videoN] [--http 8000] [--host 127.0.0.1]
        (PORT is auto-detected: CH340 on Linux /dev/ttyUSB*, macOS /dev/cu.wchusbserial*)
Then open http://localhost:8000

Safety: servo writes use a low speed/acceleration by default (adjustable in the
page), coordinate moves take at least 1 s by default, and the page has a
"Release torque" button (cmd 98).

Protocol (Hiwonder NexArm wiki, ch. 3.3): 1 Mbaud 8N1,
frame = FF FF <id> <len=2+nparams> <cmd> <params...> <~(id+len+cmd+params) & 0xFF>
id 0xFF = control board, 0x01..0x06 = bus servos (pass-through).
Torque (cmd 98) and servo registers 41 (acceleration) / 46 (goal speed) are from
Hiwonder's LeRobot driver: github.com/Hiwonder/lerobot-nexarm,
src/lerobot/motors/nexarm/nexarm.py.
"""
import argparse, json, os, struct, threading, time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import glob, sys

import serial
from serial.tools import list_ports

try:  # optional: live camera view needs OpenCV (pip install opencv-python)
    import cv2
except ImportError:
    cv2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD = 0xFF
CMD_TORQUE = 98          # all servos on/off (lerobot-nexarm nexarm.py)
REG_ACC = 0x29           # servo acceleration, 1 byte, 0-254 (0 = no ramp)
REG_GOAL_POS = 0x2A      # servo goal position, u16
REG_GOAL_SPEED = 0x2E    # servo goal speed, u16, 0-3400 raw units/s (0 = max)
DEFAULT_SPEED = 300      # slow: about 26 deg/s
DEFAULT_ACC = 20


def pkt(id_, cmd, params=b""):
    body = bytes([id_, 2 + len(params), cmd]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


# Sanity checks against documented example packets
assert pkt(BOARD, 0x02).hex() == "ffffff0202fc"
assert pkt(1, 0x03, bytes([0x2A]) + struct.pack("<H", 2048)).hex() == "ffff0105032a0008c4"
assert pkt(BOARD, 0x32, struct.pack("<6hH", 10, 0, 0, 0, 0, -10, 500)).hex() == \
    "ffffff10320a000000000000000000f6fff401ca"
assert pkt(BOARD, 0x09, struct.pack("<IIHH", 100, 100, 2, 2000)).hex() == \
    "ffffff0e0964000000640000000200d00748"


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
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._battery_poll, daemon=True).start()

    # ---------- serial I/O ----------
    def _open(self):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = self.port, 1_000_000, 0.1
        s.dtr = False
        s.rts = False
        s.open()  # note: this resets the ESP32; it needs ~8 s to boot
        self.ser = s
        self.state["connected"] = True
        self._addlog(f"[web] opened {self.port}; arm is rebooting (~8 s)")

    def send(self, data):
        with self.lock:
            if not self.ser:
                raise RuntimeError("serial port not open")
            self.ser.write(data)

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
                self._addlog(f"[web] serial error: {e}")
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
                    id_, ln = buf[i + 2], buf[i + 3]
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
                j = max(text.find(b"\n"), -1)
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
        id_, ln, cmd, p = f[2], f[3], f[4], f[5:-1]
        if id_ == BOARD and cmd == 0x0B and len(p) == 24:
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
        elif id_ == BOARD and cmd == 0x01 and len(p) == 3:
            self.state["firmware"] = ".".join(str(b) for b in p)
            self._addlog(f"[web] controller firmware {self.state['firmware']}")
        elif id_ == BOARD and cmd == 0x02 and len(p) == 2:
            mv = int.from_bytes(p, "little")
            if mv > 0:
                self.state["battery_mV"] = mv
        elif not (cmd == 0x0B):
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
        if not 1 <= sid <= 6:
            raise ValueError("servo id must be 1..6")
        pos = max(0, min(4095, pos))
        self.target = None  # coordinate target no longer valid
        # Set acceleration and speed before each position write so the move is slow.
        self.send(pkt(sid, 0x03, bytes([REG_ACC, self.state["acc"]])))
        self.send(pkt(sid, 0x03, bytes([REG_GOAL_SPEED]) + struct.pack("<H", self.state["speed"])))
        self.send(pkt(sid, 0x03, bytes([REG_GOAL_POS]) + struct.pack("<H", pos)))

    def set_motion(self, speed=None, acc=None):
        if speed is not None:
            self.state["speed"] = max(1, min(3400, int(speed)))  # never 0 (= unlimited)
        if acc is not None:
            self.state["acc"] = max(1, min(254, int(acc)))       # never 0 (= no ramp)

    def torque(self, on):
        self.target = None
        self.send(pkt(BOARD, CMD_TORQUE, bytes([1 if on else 0])))

    def incr(self, dx=0, dy=0, dz=0, dpitch=0, droll=0, dclaw=0, ms=1000):
        # The wiki's increment command (0x32) moved the arm unpredictably in tests,
        # so increments are done as absolute moves (0x08) from the last target.
        # The last target is reused for quick repeated presses so small tracking
        # errors don't accumulate; otherwise start from the measured pose.
        if self.target and time.time() - self.target_t < 3.0:
            base = dict(self.target)
        elif self.state["pose"]:
            base = dict(self.state["pose"])
        else:
            raise RuntimeError("pose unknown")
        base["x"] += float(dx); base["y"] += float(dy); base["z"] += float(dz)
        base["pitch"] += float(dpitch); base["roll"] += float(droll); base["claw"] += float(dclaw)
        self.goto(ms=ms, **base)

    def goto(self, x, y, z, pitch=0.0, roll=0, claw=0, ms=2000):
        # Verified: params Pitch(0.1 deg), X, Y, Z (mm), Roll, Claw, Time(ms)
        self.send(pkt(BOARD, 0x08, struct.pack("<6hH", int(round(float(pitch) * 10)), int(round(float(x))),
                                               int(round(float(y))), int(round(float(z))),
                                               int(round(float(roll))), int(round(float(claw))), int(ms))))
        self.target = {"x": float(x), "y": float(y), "z": float(z), "pitch": float(pitch),
                       "roll": float(roll), "claw": float(claw)}
        self.target_t = time.time()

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

    Reopens the device if it is unplugged. Captures only while someone has
    the stream open (plus a few seconds), so the camera is free otherwise.
    """

    def __init__(self, spec):
        self.spec = spec              # "auto", an index, or a /dev/video path
        self.device = None
        self.jpeg, self.seq, self.frame_t = None, 0, 0.0
        self.error = None
        self.viewers_t = 0.0
        self.cond = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    @staticmethod
    def find():
        """First USB capture device that is not a built-in laptop camera (Linux)."""
        for d in sorted(glob.glob("/sys/class/video4linux/video*"),
                        key=lambda x: int(x.rsplit("video", 1)[1])):
            try:
                name = open(d + "/name").read().strip()
                index = open(d + "/index").read().strip()
            except OSError:
                continue
            if index == "0" and not any(k in name.lower() for k in ("integrated", "built-in", "facetime")):
                return "/dev/" + os.path.basename(d)
        return None

    def _open(self):
        dev = self.spec
        if dev == "auto":
            dev = self.find() if sys.platform.startswith("linux") else 0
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

    def frames(self):
        """Yield new JPEG frames while the client keeps reading."""
        last = self.seq if self.jpeg is None else -1  # wait for a real frame
        while True:
            self.viewers_t = time.time()
            with self.cond:
                self.cond.wait_for(lambda: self.seq != last, timeout=1.0)
                if self.seq == last or self.jpeg is None:
                    continue
                last, data = self.seq, self.jpeg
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

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/camera.jpg"):
            jpg = CAM.snapshot() if CAM else None
            if jpg is None:
                return self._json({"error": CAM.error if CAM else "camera disabled"}, 503)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)
        elif self.path.startswith("/camera.mjpg"):
            if CAM is None:
                return self._json({"error": "camera disabled"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                for jpg in CAM.frames():
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                     + f"Content-Length: {len(jpg)}\r\n\r\n".encode() + jpg + b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass  # viewer closed the page
        elif self.path.startswith("/api/state"):
            st = dict(ARM.state)
            st["ready"] = ARM.ready()
            st["home"] = ARM.boot_pose
            st["log"] = list(ARM.log)[-60:]
            st["camera"] = CAM.status() if CAM else {"enabled": False}
            self._json(st)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path != "/api/cmd":
            return self._json({"error": "not found"}, 404)
        try:
            n = int(self.headers.get("Content-Length", 0))
            c = json.loads(self.rfile.read(n) or b"{}")
            t = c.pop("type")
            if t != "motion" and not ARM.ready():
                raise RuntimeError("arm not ready (booting or disconnected)")
            if t == "servo":
                ARM.servo(c["id"], c["pos"])
            elif t == "incr":
                ARM.incr(**c)
            elif t == "goto":
                ARM.goto(**c)
            elif t == "home":
                ARM.home()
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
    global ARM
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None, help="serial port (default: auto-detect)")
    ap.add_argument("--camera", default="auto",
                    help="auto (first USB camera that isn't built in), off, an index, or /dev/videoN")
    ap.add_argument("--http", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1",
                    help="use 0.0.0.0 to allow phones/tablets on the LAN")
    a = ap.parse_args()
    try:  # bind the web port first, so a failed start doesn't reset the arm
        srv = ThreadingHTTPServer((a.host, a.http), Handler)
    except OSError as e:
        raise SystemExit(f"Cannot use port {a.http} ({e.strerror}). Is the server already "
                         f"running? Stop it, or start with --http 8001.")
    global CAM
    if a.camera != "off":
        if cv2 is None:
            print("Camera view off: OpenCV not installed (pip install opencv-python).")
        else:
            CAM = Camera(a.camera)
    ARM = Arm(a.port or find_port())
    print(f"NexArm web control on http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.http}  (serial {ARM.port})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        os._exit(0)  # skip interpreter teardown; OpenCV can abort with threads still running


if __name__ == "__main__":
    main()
