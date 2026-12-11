# nexarm

Notes and tools for driving a [Hiwonder NexArm](https://wiki.hiwonder.com/projects/NexArm/en/latest/)
(ESP32 version) from a Mac (or Linux) over USB serial.

- [NEXARM.md](NEXARM.md): hardware, the USB serial protocol (frame format,
  checksum, command table with example bytes), sources and camera options.
- [web/](web/): a browser control page (sliders, coordinate buttons, live pose)
  served by a small Python/pyserial bridge. Runs on Linux and should run on macOS.

Unofficial; not affiliated with Hiwonder. Protocol details are summarised from
Hiwonder's public documentation and their
[LeRobot fork](https://github.com/Hiwonder/lerobot-nexarm).
