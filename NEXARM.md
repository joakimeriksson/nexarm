# NexArm notes (Hiwonder NexArm, ESP32 version)

Project notes for driving the arm from a Mac over USB.

## Hardware

- Controller: ESP32 board with an AT32F421 co-processor; 6 HX-30HM / HX-65HM
  magnetic-encoder **bus servos** (by ID, 0x01-0x06, broadcast 0xFE), not PWM.
- USB: serial bridge, probably CH340/CH341 (macOS has a built-in driver).
  Expect `/dev/cu.wchusbserial*`, `/dev/cu.usbserial*` or `/dev/cu.usbmodem*`.
- Joints: `shoulder_pan`, `shoulder_lift`, `elbow_flex`, `wrist_flex`,
  `wrist_roll`, `gripper`. Positions 0-4095, 2048 is centre.

## Protocol (USB serial, 1 000 000 baud, 8N1, little-endian)

Frame: `FF FF <id> <len> <cmd> <args...> <checksum>`
- `len` = len(args) + 2
- `checksum` = `~(id + len + cmd + sum(args)) & 0xFF`
- `id` 0xFF = the controller; 0x01-0x06 = pass-through to that servo.

Controller commands (id 0xFF):

| cmd | meaning | example |
|---|---|---|
| 0x01 | firmware version | `FF FF FF 02 01 FD` |
| 0x02 | battery voltage (mV) | `FF FF FF 02 02 FC` |
| 0x03 | run action group | `FF FF FF 03 03 01 F9` |
| 0x04 | stop action group | |
| 0x08 | end-effector X/Y/Z + time | |
| 0x0B | read end-effector X/Y/Z | `FF FF FF 02 0B F3` |
| 0x32 | relative move | |
| 56 (0x38) | motion params: acc (0-254), speed u16 (0-3400) | |
| 68 (0x44) | LeRobot bridge mode on/off (1/0) | |
| 96 (0x60) | read 6 joint positions (reply 6 x int16) | `FF FF FF 02 60 9E` |
| 97 (0x61) | write 6 joint positions (6 x int16, no reply) | |
| 98 (0x62) | torque all servos on/off (1/0) | |

Servo register writes (id 0x01-0x06, cmd 0x03, then register, then value):
0x28 torque (0/1), 0x29 acceleration (0-254), 0x2A goal position (u16),
0x2E goal speed (u16, 0-3400). Example: servo 1 to 2048 =
`FF FF 01 05 03 2A 00 08 C4`.

The firmware may print debug text on the same port: parse by header and
checksum, and retry reads.

## Measured on our arm

Measured, not from Hiwonder's docs: one arm, USB from Linux, December 2026.
**Controller firmware version unknown** (cmd 0x01 not read yet); the boot log's
servo firmware check reports `1.0.2`. The 0x08 and 0x32 findings below may
depend on the controller firmware. Command layouts are from the wiki's
[section 3.3][wiki-proto] unless noted.

- USB bridge is a **CH340** (`1a86:7523`); on Linux it appears as `/dev/ttyUSB*`
  (the user needs the `dialout` group).
- **Opening the port resets the ESP32**, even with DTR/RTS set low in pyserial
  before opening. The firmware answers commands **about 8 s** later. Keep the
  port open. What the arm does physically during that reboot was not watched.
  In the reported pose there was no movement: across five reboots the first
  status frame after boot matched the last pose before it within 1-2 mm. Once,
  between two runs a few minutes apart, the pose differed (gripper 155 mm
  lower); the arm may have been moved by hand in between.
- Text debug output shares the port: the servo firmware check (`[OTA] ...`),
  servo PID settings for IDs 1-6, the Wi-Fi AP start, and
  `[BT] current_bt_mode=0 (BLE)` or `=1 (PS3)`. Bytes that look like junk at
  1 Mbaud before that are the ESP32 ROM bootloader (115200 baud).
- After boot the controller **streams a status frame** several times per second,
  unasked: `FF FF FF 1A 0B` + 12 x int16 LE + checksum. Our reading of the
  values: X, Y, Z (mm), pitch (0.1 deg), roll, claw, then servo positions 1-6
  (0-4095). The XYZ part matches the wiki's 0x0B reply; the rest is inferred
  from values changing as expected when joints moved.
- For each command received, the firmware logs a line of the form
  `[CB] id=0x<id> cmd=<cmd> len=<len>`, e.g. `[CB] id=0xFF cmd=2 len=2` for a
  battery query.
- Battery (0x02) reply, full frame: `FF FF FF 04 02 E4 30 E6`, i.e. `E4 30` LE
  = 12 516 mV on the 12.5 V adapter; checksum `~(FF+04+02+E4+30) & FF = E6`.
  The first reply after boot can be 0 mV.
- **0x08 (absolute move) works**, with the wiki's order: pitch, X, Y, Z (mm),
  roll, claw (int16), time (u16 ms). Example from the wiki (pitch 0, X 200,
  Y 100, Z 200, roll 0, claw 0, 1000 ms):
  `FF FF FF 10 08 00 00 C8 00 64 00 C8 00 00 00 00 00 E8 03 09`, checksum
  `~(FF+10+08+C8+64+C8+E8+03) & FF = 09`. **Pitch is in 0.1 deg on our arm**,
  although the wiki says degrees: sending pitch `-351` returned the arm to the
  pose it reports as -35.1 deg, and -351 deg would be out of range.
  X, Y and claw land within about 1 mm of the target; Z lifts from a low pose
  fall 10-15 mm short.
- **0x32 (relative move) did not behave as documented.** We sent the wiki's
  order, dX, dY, dZ, dPitch (0.1 deg), dRoll, dClaw (int16) + time, with
  "dZ = +10" and then "dZ = -10", from two poses:
  - from Z = 280 mm: +10 gave Z -7 mm, pitch -3.6 deg, X and Y unchanged;
    -10 gave Z +4 mm, pitch +2.6 deg.
  - from Z = 125 mm: +10 gave X +8 mm, Z -3 mm, pitch -3.3 deg; -10 gave
    X +11 mm, Z +4 mm, pitch +3.8 deg.

  Y never changed, so a pitch-first order like 0x08's (which would put the
  +10 in Y) does not explain it either. The wiki's example 2 is consistent
  with itself: negative dClaw (`F6 FF` = -10) opens the gripper. Not yet
  retested; steps done as 0x08 moves from the current pose work.
- Single-servo position write (cmd 0x03, register 0x2A) works; the base servo
  settles a few counts short of the target.
- USB commands work in both Bluetooth modes (BLE app and PS3 controller).
- Near the top of the workspace (Z = 280 mm) "up" cannot be reached; the
  arm tilts the wrist instead.

### PS3 controller

From the wiki ([section 1.7][wiki-ps3]): the controller is Bluetooth, with no
USB dongle. Press KEY2 on the arm until the display shows "Switch to PS3" and
press KEY2 again to confirm; the arm restarts (its log then says it is waiting
for the controller's MAC). The MAC printed on the controller must match the
arm's "PS3 MAC" setting. Hold the controller's power button; when only light 1
stays on it is paired. Select+Start toggles coordinate mode (one beep) and
servo mode (two beeps); Start alone resets the arm.

[wiki-proto]: https://wiki.hiwonder.com/projects/NexArm/en/esp32-version/docs/3_Motion_Control.html#_3-3-serial-protocol-analysis
[wiki-ps3]: https://wiki.hiwonder.com/projects/NexArm/en/esp32-version/docs/1_Getting_Started_NexArm.html#_1-7-wireless-controller-control

## Sources

- LeRobot fork with a Python driver (Apache-2.0):
  https://github.com/Hiwonder/lerobot-nexarm
  (`src/lerobot/motors/nexarm/nexarm.py`, `examples/nexarm/`,
  `HX30HM_PROTOCOL.md`)
- Docs: https://wiki.hiwonder.com/projects/NexArm/en/latest/
  (protocol: `esp32-version/docs/3_Motion_Control.html`, section 3.3)
- Firmware source (Arduino): Google Drive links on the wiki.

## Camera

Not part of the ESP32 version. Options: a light USB webcam on the gripper
(eye-in-hand, needs a bracket and cable slack) or a fixed overhead webcam
(eye-to-hand, calibrate pixels to arm X/Y/Z with cmd 0x08/0x0B). The ROS 2
kit version ships a depth camera and a Pi 5 / Jetson host.
