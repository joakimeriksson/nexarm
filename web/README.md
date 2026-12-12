# NexArm web control

A small browser UI for the NexArm (ESP32 version) over USB serial, modelled on
the Wonderbot app. One Python file serves the page and keeps the serial port
open (opening the port resets the arm, so we open it once).

```
pip install pyserial
pip install opencv-python      # optional: live camera view
python3 web/server.py          # auto-detects the CH340 port
# open http://localhost:8000
```

Options: `--port /dev/cu.wchusbserial…` to pick the port, `--camera` to pick
the camera (`auto`, `off`, an index or `/dev/videoN`), `--http 8001` for
another web port. `--host 0.0.0.0` allows phones/tablets on the LAN: the server
then prints a URL with a random token, and only requests carrying that token
are accepted. Anyone who has the URL can move the arm and see the camera.

Features:
- live pose (X/Y/Z/pitch/roll/claw) from the arm's status stream, battery voltage,
  Bluetooth mode (BLE app / PS3 controller), controller firmware version
- **Slider control**: one slider per servo (raw position), with servo speed and
  acceleration controls (default slow: speed 300 ≈ 26°/s, acceleration 20)
- **Coordinate control**: X/Y/Z/pitch/roll/claw step buttons (arrow keys and
  PgUp/PgDn work too) and a "go to position" form
- **Home**: returns to the pose the arm had when the server started
- **Stop** (or Esc, anywhere on the page): holds the arm where it is. Unlike
  Release torque it doesn't make the arm go limp; it doesn't change torque
  either, so after a release use Torque on. It needs a status frame from the last
  0.5 s and refuses otherwise (the error shows as a message), so it never jumps
  back to an old pose. In full-screen camera view the browser uses Esc to leave
  full screen, so press Esc twice, or click Stop. After a coordinate move it sends one absolute
  move (0x08) to the measured pose in 0.5 s; after slider moves it sets each
  servo's goal to its measured position. The reported pose lags by up to one
  status frame, so the arm may step back slightly. Not yet tried on the arm.
- **Release torque / Torque on**: all servos limp or holding (cmd 98). Hold
  the arm before releasing: it falls. These buttons work whenever the serial
  port is open, even if the arm's status stream has stopped.
- **Log**: the firmware's debug output
- **Camera**: live view from a USB camera if OpenCV is installed. The page
  fetches one JPEG at a time from `/camera.jpg` (about 14 per second) and pauses
  while its tab is hidden; `/camera.mjpg` is an MJPEG stream for other clients.
  The camera is opened only while someone is viewing and released about 5 s
  after. `--camera auto` on Linux picks the first capture device whose name
  doesn't look built in (best effort: a USB webcam with another name can still
  be picked, so pass `--camera /dev/videoN` to be sure). On macOS and Windows
  `auto` leaves the camera off, so the built-in camera is never opened by
  accident: pass `--camera 1` (or another index).

## Safety

- **Starts slow.** Each servo write sets acceleration and goal speed first; both
  are adjustable but never 0 (0 means unlimited). Coordinate moves take
  0.5-10 s (clamped on the server); defaults are 1 s per step, 2 s for "go to",
  2.5 s for Home.
- **Limits on the server.** Servo positions are clamped to `SERVO_LIMITS` and
  coordinate targets outside `COORD_LIMITS` are rejected (both in `server.py`;
  the page reads them from `/api/state`). These are conservative guesses around
  the home pose and **have not been tested against the arm's hard stops**.
  Sliders write servo positions directly, which bypasses the firmware's own limits.
- **Only this page can drive the arm.** The API accepts only JSON requests whose
  `Host` (and `Origin`, if sent) is this server on localhost, so other websites
  open in the browser cannot send commands or read state (cross-site requests,
  DNS rebinding); the same applies to the camera endpoints. Beyond localhost a
  start-up token is required instead.
- If the serial port drops, the server reopens it, which reboots the arm; the
  log says so.
- Ctrl+C stops the server; the arm keeps its last state (torque stays as it was).

## Protocol notes

| Fact | Source |
|---|---|
| Frame format, checksum, cmds 0x01, 0x02, 0x08, 0x09, 0x0B, servo register 0x2A | wiki [section 3.3](https://wiki.hiwonder.com/projects/NexArm/en/esp32-version/docs/3_Motion_Control.html); packets checked against its examples in `server.py` |
| Torque cmd 98; registers 0x29 acceleration (0-254), 0x2E goal speed (0-3400) | Hiwonder's [lerobot-nexarm driver](https://github.com/Hiwonder/lerobot-nexarm/blob/main/src/lerobot/motors/nexarm/nexarm.py) |
| Opening the port reboots the arm; ~8 s until it answers | measured on our arm |
| Packets need about 20 ms between them, or some are dropped | measured on our arm |
| Speed register 0x2E limits speed in counts/s (150 → 147 counts/s measured) | measured on our arm |
| cmd 0x01 replies with 6 bytes (ESP32 then AT32 version), not 3 as in the wiki | measured on our arm |
| Unasked status frame `FF FF FF 1A 0B` + 12 × int16 (X, Y, Z, pitch in 0.1°, roll, claw, servos 1-6) | measured on our arm; the wiki documents only the X/Y/Z part |
| 0x08 pitch unit is 0.1° | measured on our arm |

"Measured on our arm": controller firmware ESP32 1.0.0 / AT32 1.0.2.

Step buttons send absolute moves (0x08) from the last target. The relative
move (0x32, wiki order dX, dY, dZ, ...) moves X and Y as documented on our arm,
but dZ = ±10 changed Z by 0-1 mm and only tilted the wrist, so it is not used.

## API

Used by the page: `GET /api/state`, `POST /api/cmd` with JSON
`{"type": "servo", "id": 1, "pos": 2048}`, `{"type": "incr", "dx": 10, "ms": 1000}`,
`{"type": "goto", "x": 134, "y": 0, "z": 280, "pitch": 0, "roll": 0, "claw": -54, "ms": 2000}`,
`{"type": "home"}`, `{"type": "stop"}`, `{"type": "beep"}`, `{"type": "torque", "on": false}`,
`{"type": "motion", "speed": 300, "acc": 20}`.
Send `Content-Type: application/json`, and `X-Token: <token>` beyond localhost.

Limits on the server, whatever the request says: servo positions are clamped
to `SERVO_LIMITS`; coordinates outside `COORD_LIMITS` are refused; a
coordinate move takes at least 10 ms per mm (and per degree of pitch, roll or
claw) from the measured pose, and from the last target if it was set in the
past 10.5 s, at least 0.5 s and at most the 10 s cap (so the longest diagonal
runs slightly faster than 100 mm/s), and 3 s while no pose is known;
servo speed is capped at 1500 and acceleration at 120, as on the page. These
are guesses, not measured limits. Camera: 404 when the camera is off, 503 when
it is on but has no picture (`/camera.jpg` waits up to 3 s for the first one).

Cross-site requests are refused by `Host`/`Origin` and, for browsers that send
it, `Sec-Fetch-Site`. In a browser without `Sec-Fetch-Site` (Safari before 16.4, see
[MDN](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Sec-Fetch-Site)),
another site's `<img>` could still switch the camera on, though not read it.

## Tested

- On the arm (Linux, Ubuntu 22.04, Python 3.10, pyserial 3.5; servo firmware
  1.0.2), with an earlier version of this code: live pose, battery, beep,
  X/Y/Z/claw steps, base servo slider, Home.
- Against a simulated arm on a pseudo-terminal: request checks (foreign Host or
  Origin, non-JSON, token), clamping and rejection of moves, acceleration and
  speed sent before each servo position, torque release while the status
  stream is stalled.
- Camera, on Linux with a 640×480 UVC camera: auto-detection skipped the
  built-in camera; `/camera.jpg` gave the first frame after 0.5 s, then about
  14 per second; the device was free again after the viewer left; replugging
  recovered. The page's live view was checked in a browser with the camera
  mounted on the gripper (looking down at the jaws and the table).
- On the arm with this version's packet timing (controller firmware ESP32 1.0.0 /
  AT32 1.0.2): firmware readout, battery, speed register (base turns at 147
  counts/s with speed 150, about 3x faster with 1500), 16 of 16 base moves
  arrived with 20 ms between packets.
- **Not yet tested on the arm:** torque release/on, slider range limits, Stop,
  the distance-based minimum move time.
  Not tested on macOS.
- Only one program can use the serial port at a time.
