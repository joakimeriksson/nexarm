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

Options: `--port /dev/cu.wchusbserial…` to pick the port, `--camera` to pick the
camera (`auto`, `off`, an index or `/dev/videoN`), `--http 8001` for
another web port, `--host 0.0.0.0` to allow phones/tablets on the LAN (anyone
on that network can then move the arm).

Features:
- live pose (X/Y/Z/pitch/roll/claw) from the arm's status stream, battery voltage,
  Bluetooth mode (BLE app / PS3 controller)
- **Slider control**: one slider per servo (raw position, 0-4095), with servo
  speed and acceleration controls (default slow: speed 300, acceleration 20)
- **Coordinate control**: X/Y/Z/pitch/roll/claw step buttons (arrow keys and
  PgUp/PgDn work too) and a "go to position" form
- **Home**: returns to the pose the arm had when the server started
- **Release torque / Torque on**: all servos limp or holding (cmd 98). Hold
  the arm before releasing: it falls.
- **Log**: the firmware's debug output
- **Camera**: live view from a USB camera (MJPEG at `/camera.mjpg`), if OpenCV
  is installed. `auto` picks the first USB camera that is not a built-in laptop
  camera on Linux; on macOS it uses index 0 (often the built-in camera, so pass
  `--camera 1`). The camera is opened only while the page is open and released
  a few seconds after.

Notes:
- The arm needs about 8 s after the server starts before it takes commands
  (the dot turns green).
- Sliders write servo positions directly, which bypasses the firmware's limits.
  Their ranges are limited conservatively in `SERVOS` in `index.html`; the limits
  have not been tested on the arm.
- Step buttons send absolute moves (cmd 0x08) from the last target. The
  relative-move command (0x32) did not move the arm as we read the wiki
  (a "+10 mm Z" step moved it forward and down), so it is not used.
- Coordinate moves default to 1 s per step, 2 s for "go to", 2.5 s for Home.
- Servo writes set acceleration (register 0x29) and goal speed (0x2E) before
  each position (0x2A); torque is cmd 98. Both are from Hiwonder's
  [lerobot-nexarm driver](https://github.com/Hiwonder/lerobot-nexarm/blob/main/src/lerobot/motors/nexarm/nexarm.py).
  The other commands follow the wiki's
  [serial protocol section](https://wiki.hiwonder.com/projects/NexArm/en/esp32-version/docs/3_Motion_Control.html).
- Only one program can use the serial port at a time.

API (used by the page): `GET /api/state`, `POST /api/cmd` with JSON
`{"type": "servo", "id": 1, "pos": 2048}`, `{"type": "incr", "dx": 10, "ms": 500}`,
`{"type": "goto", "x": 134, "y": 0, "z": 280, "pitch": 0, "roll": 0, "claw": -54, "ms": 1500}`,
`{"type": "home"}`, `{"type": "beep"}`, `{"type": "torque", "on": false}`,
`{"type": "motion", "speed": 300, "acc": 20}`.

Tested on Linux (Ubuntu 22.04, Python 3.10, pyserial 3.5); the arm's boot log
reports servo firmware 1.0.2 (the page shows the controller firmware version).
Tested on the arm: live pose, battery, beep, X/Y/Z/claw steps, base servo
slider, Home. Not yet tested on the arm: the speed/acceleration settings, torque
release/on, slider range limits. Camera tested on Linux with a 640x480 UVC camera (about 21 fps through the
page's stream, unplug/replug recovers). Not tested on macOS.
