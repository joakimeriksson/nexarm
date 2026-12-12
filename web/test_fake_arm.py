"""Test web/server.py against a simulated arm on a pseudo-terminal (no hardware needed).

Linux/macOS:
    python3 web/test_fake_arm.py web/server.py 8021              # localhost mode
    python3 web/test_fake_arm.py web/server.py 8022 127.0.0.2    # token mode (Linux)
"""
import json, math, os, pty, struct, subprocess, sys, threading, time, tty, http.client

SERVER = sys.argv[1]
PORT = int(sys.argv[2])
HOST = sys.argv[3] if len(sys.argv) > 3 else "127.0.0.1"

master, slave = pty.openpty()
tty.setraw(master)
tty.setraw(slave)
slave_path = os.ttyname(slave)

def pkt(id_, cmd, params=b""):
    body = bytes([id_, 2 + len(params), cmd]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])

received = []
streaming = threading.Event(); streaming.set()
def fake_arm():
    status = pkt(0xFF, 0x0B, struct.pack("<12h", 78, 0, 124, -351, 0, -54, 2048, 2591, 1075, 2018, 2048, 1432))
    os.write(master, b"[BT] current_bt_mode=1 (PS3)\n")
    buf = b""
    while True:
        if streaming.is_set():
            os.write(master, status)
        try:
            import select
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                buf += os.read(master, 4096)
                while b"\xff\xff" in buf:
                    i = buf.index(b"\xff\xff")
                    if len(buf) < i + 4: break
                    end = i + 4 + buf[i + 3]
                    if len(buf) < end: break
                    f = buf[i:end]; buf = buf[end:]
                    received.append(f.hex(" "))
                    if f[4] == 0x01: os.write(master, pkt(0xFF, 0x01, bytes([1, 0, 0, 1, 0, 2])))  # as measured: ESP32 1.0.0, AT32 1.0.2
                    if f[4] == 0x02: os.write(master, pkt(0xFF, 0x02, struct.pack("<H", 12516)))
        except OSError:
            return
threading.Thread(target=fake_arm, daemon=True).start()

proc = subprocess.Popen([sys.executable, "-I", "-u", SERVER, "--port", slave_path, "--http", str(PORT),
                         "--host", HOST, "--camera", "off"] if "--camera" in open(SERVER).read() else
                        [sys.executable, "-I", "-u", SERVER, "--port", slave_path, "--http", str(PORT), "--host", HOST],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
banner = proc.stdout.readline().strip(); banner += " " + (proc.stdout.readline().strip() if "token" not in banner and HOST != "127.0.0.1" else "")
token = banner.split("token=")[1].split()[0] if "token=" in banner else None

def req(method, path, body=None, headers=None, host_hdr=None):
    c = http.client.HTTPConnection(HOST, PORT, timeout=5)
    h = {"Host": host_hdr or f"localhost:{PORT}"}
    h.update(headers or {})
    c.request(method, path, body=json.dumps(body) if isinstance(body, dict) else body, headers=h)
    r = c.getresponse(); d = r.read()
    try: d = json.loads(d)
    except Exception: d = d[:60]
    return r.status, d

def wait_ready(hdrs=None, host_hdr=None):
    for _ in range(50):
        try:
            s, d = req("GET", "/api/state", headers=hdrs, host_hdr=host_hdr)
            if s == 200 and d.get("ready"): return d
        except Exception: pass
        time.sleep(0.1)
    raise SystemExit("server never ready: " + (proc.stdout.read() if proc.poll() is not None else "still running"))

J = {"Content-Type": "application/json"}
results = []
def check(name, cond, info=""):
    results.append(cond); print(("PASS " if cond else "FAIL ") + name, info if not cond else "")

try:
    if token is None:
        d = wait_ready()
        check("state ok + limits present", "limits" in d and d["limits"]["servo"]["2"] == [1800, 3300])
        time.sleep(0.5); d = req("GET", "/api/state")[1]
        check("firmware read via 0x01 (6-byte reply)", d["firmware"] == "ESP32 1.0.0 / AT32 1.0.2", d.get("firmware"))
        check("foreign Host blocked (DNS rebinding)", req("GET", "/api/state", host_hdr=f"evil.example:{PORT}")[0] == 403)
        check("foreign Origin blocked", req("POST", "/api/cmd", {"type": "beep"}, {**J, "Origin": "http://evil.example"})[0] == 403)
        check("text/plain POST blocked", req("POST", "/api/cmd", '{"type":"beep"}', {"Content-Type": "text/plain"})[0] == 415)
        check("same-origin POST ok", req("POST", "/api/cmd", {"type": "beep"}, {**J, "Origin": f"http://localhost:{PORT}"})[1].get("ok") is True)
        received.clear()
        req("POST", "/api/cmd", {"type": "goto", "x": 100, "y": 0, "z": 150, "pitch": 0, "roll": 0, "claw": -54, "ms": 0}, J); time.sleep(0.2)
        ms = int.from_bytes(bytes.fromhex(received[-1].replace(" ", ""))[17:19], "little") if received else None
        check("ms=0 clamped to 500", ms == 500, received[-1:] )
        received.clear()
        req("POST", "/api/cmd", {"type": "goto", "x": 78, "y": 0, "z": 124, "pitch": 0, "roll": 180, "claw": -54, "ms": 0}, J); time.sleep(0.2)
        ms = int.from_bytes(bytes.fromhex(received[-1].replace(" ", ""))[17:19], "little") if received else None
        check("roll dominates (same X/Y/Z): 180 deg -> 1800 ms", ms == 1800, ms)
        s, d = req("POST", "/api/cmd", {"type": "goto", "x": 100, "y": 0, "z": 1000, "ms": 1000}, J)
        check("z=1000 rejected", s == 400 and "outside" in d["error"], d)
        s, d = req("POST", "/api/cmd", {"type": "goto", "x": "nan", "y": 0, "z": 150}, J)
        check("NaN rejected", s == 400, d)
        pose = req("GET", "/api/state")[1]["pose"]
        received.clear()
        req("POST", "/api/cmd", {"type": "goto", "x": -300, "y": 300, "z": 300, "pitch": 0, "roll": 0, "claw": -54, "ms": 0}, J); time.sleep(0.2)
        ms = int.from_bytes(bytes.fromhex(received[-1].replace(" ", ""))[17:19], "little") if received else None
        # The last target (the roll move) sits at the pose's X/Y/Z, so the pose decides.
        want = int(math.dist((-300, 300, 300), (pose["x"], pose["y"], pose["z"])) * 10)
        check("long move: ms=0 raised to 10 ms/mm", ms == want, (ms, want))
        received.clear()
        req("POST", "/api/cmd", {"type": "stop"}, J); time.sleep(0.2)
        f = bytes.fromhex(received[-1].replace(" ", "")) if received else b""
        check("stop after goto: one 0x08 to the measured pose in 500 ms", len(received) == 1 and f[4] == 0x08
              and struct.unpack("<6hH", f[5:19]) == (-351, 78, 0, 124, 0, -54, 500), received)
        req("POST", "/api/cmd", {"type": "motion", "speed": 3400, "acc": 254}, J)
        d = req("GET", "/api/state")[1]
        check("speed/acc capped at the page's maxima", (d["speed"], d["acc"]) == (1500, 120), (d["speed"], d["acc"]))
        req("POST", "/api/cmd", {"type": "motion", "speed": 300, "acc": 20}, J)
        check("cross-site <img> blocked (Sec-Fetch-Site)", req("GET", "/camera.jpg", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403)
        check("same-site (other localhost port) blocked", req("GET", "/api/state", headers={"Sec-Fetch-Site": "same-site"})[0] == 403)
        check("same-origin fetch allowed", req("GET", "/api/state", headers={"Sec-Fetch-Site": "same-origin"})[0] == 200)
        check("camera off: both camera URLs 404", req("GET", "/camera.jpg")[0] == 404 and req("GET", "/camera.mjpg")[0] == 404)
        received.clear()
        req("POST", "/api/cmd", {"type": "servo", "id": 2, "pos": 4000}, J); time.sleep(0.2)
        pos = int.from_bytes(bytes.fromhex(received[-1].replace(" ", ""))[6:8], "little") if received else None
        check("servo 2 pos 4000 clamped to 3300", pos == 3300, received)
        received.clear()
        req("POST", "/api/cmd", {"type": "stop"}, J); time.sleep(0.3)
        goals = [(bytes.fromhex(r.replace(" ", ""))[2], int.from_bytes(bytes.fromhex(r.replace(" ", ""))[6:8], "little")) for r in received]
        check("stop after servo move: each goal set to its measured position",
              goals == list(zip(range(1, 7), [2048, 2591, 1075, 2018, 2048, 1432])), received)
        received.clear()
        req("POST", "/api/cmd", {"type": "servo", "id": 2, "pos": 4000}, J); time.sleep(0.2)
        check("servo write sends acc + speed first", len(received) == 3 and received[0].split()[5] == "29" and received[1].split()[5] == "2e", received)
        streaming.clear(); time.sleep(1.0)  # pose 1 s old: arm still "ready", but too old to stop on
        received.clear()
        s, d = req("POST", "/api/cmd", {"type": "stop"}, J); time.sleep(0.2)
        check("stop refused on a 1 s old pose (nothing sent)", s == 400 and "no fresh pose" in d["error"] and not received, (d, received))
        time.sleep(1.3)
        s, d = req("POST", "/api/cmd", {"type": "beep"}, J)
        check("move refused when status stalled", s == 400 and "not ready" in d["error"], d)
        received.clear()
        s, d = req("POST", "/api/cmd", {"type": "torque", "on": False}, J); time.sleep(0.2)
        check("torque release works when status stalled", d.get("ok") is True and received and received[-1] == "ff ff ff 03 62 00 9b", (d, received))
        streaming.set()
    else:
        hostport = f"{HOST}:{PORT}"
        check("no token -> 403", req("GET", "/api/state", host_hdr=hostport)[0] == 403)
        check("wrong token -> 403", req("GET", "/api/state?token=nope", host_hdr=hostport)[0] == 403)
        wait_ready({"X-Token": token}, hostport)
        check("token header -> 200", req("GET", "/api/state", headers={"X-Token": token}, host_hdr=hostport)[0] == 200)
        check("token POST ok", req("POST", "/api/cmd", {"type": "beep"}, {**J, "X-Token": token}, host_hdr=hostport)[1].get("ok") is True)
        check("token + foreign Origin -> 403", req("POST", "/api/cmd", {"type": "beep"}, {**J, "X-Token": token, "Origin": "http://evil.example"}, host_hdr=hostport)[0] == 403)
        check("page served without token", req("GET", "/", host_hdr=hostport)[0] == 200)
finally:
    proc.terminate()
print(f"{sum(results)}/{len(results)} passed")
