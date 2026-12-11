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
