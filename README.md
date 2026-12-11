# nexarm

Notes and tools for driving a [Hiwonder NexArm](https://wiki.hiwonder.com/projects/NexArm/en/latest/)
(ESP32 version) from a Mac over USB serial.

- [NEXARM.md](NEXARM.md): hardware, the USB serial protocol (frame format,
  checksum, command table with example bytes), sources and camera options.

Unofficial; not affiliated with Hiwonder. Protocol details are summarised from
Hiwonder's public documentation and their
[LeRobot fork](https://github.com/Hiwonder/lerobot-nexarm).

## Reviews

Open pull requests get an automated review from `scripts/review-prs.sh`: a
fresh Claude session with no tools reads the diff and the process card and
returns text, which the script posts as a review comment headed "Automated
Claude review". It never approves or merges; a person decides.

Limits: a pull request written to manipulate the reviewer can still steer
what the review says, so treat it as one input, not a verdict. The script
removes images and raw HTML, defuses @mentions, and withholds any review
that contains an e-mail address or a local path. `DRY_RUN=1` prints instead
of posting.
