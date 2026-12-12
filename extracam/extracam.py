#!/usr/bin/env python3
"""extracam: show the USB cameras in the browser (no arm needed).

Usage:  python3 extracam/extracam.py [--http 8010] [--builtin]
Then open http://localhost:8010

- Finds USB cameras on Linux (skips the laptop's built-in camera unless
  --builtin) and notices cameras being plugged in or out.
- Each camera is opened only while its picture is being viewed, and released
  about 5 s after.
- Only answers requests from this machine's own page (Host/Origin check).
"""
import argparse
import glob
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
RESOLUTIONS = [(640, 480), (1280, 720), (1920, 1080)]
BUILTIN_WORDS = ("integrated", "built-in", "facetime")


def _read(path):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def list_cameras(include_builtin=False):
    """Capture devices (V4L2 index 0) with a readable label and USB id (Linux)."""
    cams = []
    for d in sorted(glob.glob("/sys/class/video4linux/video*"),
                    key=lambda x: int(x.rsplit("video", 1)[1])):
        if _read(d + "/index") != "0":
            continue  # metadata node, not a picture
        name = _read(d + "/name").split(":")[0]
        if not include_builtin and any(w in name.lower() for w in BUILTIN_WORDS):
            continue
        usb = os.path.realpath(d + "/device/..")
        vid, pid = _read(usb + "/idVendor"), _read(usb + "/idProduct")
        cams.append({"id": os.path.basename(d), "device": "/dev/" + os.path.basename(d),
                     "name": name, "usb": f"{vid}:{pid}" if vid else ""})
    return cams


class Camera:
    def __init__(self, device):
        self.device = device
        self.want = (1280, 720)
        self.opened_for = None
        self.size = None
        self.jpeg, self.frame_t, self.fps = None, 0.0, 0.0
        self.error = None
        self.viewers_t = 0.0
        self.alive = True
        self.cond = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _open(self):
        cap = cv2.VideoCapture(self.device, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise RuntimeError(f"cannot open {self.device} (in use by another program?)")
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))  # needed for high resolutions
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.want[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.want[1])
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.opened_for = self.want
        return cap

    def _run(self):
        cap, n, t0 = None, 0, time.time()
        while self.alive:
            idle = time.time() - self.viewers_t > 5
            if idle or (cap is not None and self.opened_for != self.want):
                if cap is not None:
                    cap.release()
                    cap = None
                if idle:
                    time.sleep(0.2)
                    continue
            if cap is None:
                try:
                    cap = self._open()
                    self.error = None
                    n, t0 = 0, time.time()
                except Exception as e:
                    self.error = str(e)
                    time.sleep(2)
                    continue
            ok, frame = cap.read()
            if not ok:
                self.error = "no picture (unplugged?)"
                cap.release()
                cap = None
                time.sleep(1)
                continue
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                n += 1
                if time.time() - t0 >= 2:
                    self.fps, n, t0 = n / (time.time() - t0), 0, time.time()
                with self.cond:
                    self.jpeg, self.frame_t = buf.tobytes(), time.time()
                    self.size = (frame.shape[1], frame.shape[0])
                    self.cond.notify_all()
        if cap is not None:
            cap.release()

    def snapshot(self, timeout=4.0):
        """Latest JPEG; waits for the first frame after the camera opens."""
        self.viewers_t = time.time()
        with self.cond:
            self.cond.wait_for(lambda: self.jpeg is not None and time.time() - self.frame_t < 1.0,
                               timeout=timeout)
            fresh = self.jpeg is not None and time.time() - self.frame_t < 1.0
            return self.jpeg if fresh else None

    def status(self):
        return {"size": self.size, "want": self.want, "fps": round(self.fps, 1),
                "error": self.error, "active": time.time() - self.viewers_t < 5}


CAMS = {}          # id -> Camera
INFO = []          # last scan
LOCK = threading.Lock()
HTTP_PORT = 8010
INCLUDE_BUILTIN = False


def scan_loop():
    global INFO
    while True:
        found = list_cameras(INCLUDE_BUILTIN)
        with LOCK:
            ids = {c["id"] for c in found}
            for cid in list(CAMS):
                if cid not in ids:
                    CAMS.pop(cid).alive = False
            for c in found:
                if c["id"] not in CAMS:
                    CAMS[c["id"]] = Camera(c["device"])
            INFO = found
        time.sleep(2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _allowed(self):
        """Only this machine's own page: blocks other websites (cross-site
        requests, DNS rebinding) from reading the cameras. A cross-site <img>
        sends no Origin but is marked by Sec-Fetch-Site, so it can't switch a
        camera on either."""
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return False
        local = {f"{h}:{HTTP_PORT}" for h in ("localhost", "127.0.0.1", "[::1]")}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in local and (
            origin is None or origin in {f"http://{h}" for h in local})

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path in ("/", "/index.html"):  # static page, no camera access
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if not self._allowed():
            return self._json({"error": "forbidden"}, 403)
        if u.path == "/api/cameras":
            with LOCK:
                out = [dict(c, **CAMS[c["id"]].status()) for c in INFO if c["id"] in CAMS]
            return self._json({"cameras": out, "resolutions": RESOLUTIONS})
        if u.path.startswith("/cam/") and u.path.endswith(".jpg"):
            cid = u.path[len("/cam/"):-len(".jpg")]
            with LOCK:
                cam = CAMS.get(cid)
            if cam is None:
                return self._json({"error": "no such camera"}, 404)
            jpg = cam.snapshot()
            if jpg is None:
                return self._json({"error": cam.error or "no picture yet"}, 503)
            return self._send(200, jpg, "image/jpeg")
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlsplit(self.path)
        if not self._allowed():
            return self._json({"error": "forbidden"}, 403)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._json({"error": "Content-Type must be application/json"}, 415)
        if u.path != "/api/resolution":
            return self._json({"error": "not found"}, 404)
        try:
            c = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if "id" not in c:
                raise ValueError("missing camera id")
            w, h = int(c["w"]), int(c["h"])
            if (w, h) not in RESOLUTIONS:
                raise ValueError("unsupported resolution")
            with LOCK:
                cam = CAMS.get(c.get("id"))
                if cam is not None:
                    cam.want = (w, h)
            if cam is None:  # answer outside the lock, so a slow client can't stall the scan
                return self._json({"ok": False, "error": "no such camera"}, 404)
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)


def main():
    global HTTP_PORT, INCLUDE_BUILTIN
    ap = argparse.ArgumentParser(description="Show the USB cameras in the browser.")
    ap.add_argument("--http", type=int, default=8010)
    ap.add_argument("--builtin", action="store_true", help="also show the laptop's built-in camera")
    a = ap.parse_args()
    HTTP_PORT, INCLUDE_BUILTIN = a.http, a.builtin
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.http), Handler)
    except OSError as e:
        raise SystemExit(f"Cannot use port {a.http} ({e.strerror}); try --http {a.http + 1}")
    threading.Thread(target=scan_loop, daemon=True).start()
    print(f"extracam on http://127.0.0.1:{a.http}", flush=True)  # bound to IPv4 only
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        os._exit(0)  # skip teardown: OpenCV can abort while capture threads run


if __name__ == "__main__":
    main()
