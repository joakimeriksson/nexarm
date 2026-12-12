# nexarm

Notes and tools for driving a [Hiwonder NexArm](https://wiki.hiwonder.com/projects/NexArm/en/latest/)
(ESP32 version) from a Mac (or Linux) over USB serial.

- [NEXARM.md](NEXARM.md): hardware, the USB serial protocol (frame format,
  checksum, command table with example bytes), sources and camera options.
- [web/](web/): a browser control page (sliders, coordinate buttons, live pose)
  served by a small Python/pyserial bridge. Runs on Linux and should run on macOS.
- [extracam/](extracam/): shows the USB cameras in the browser (no arm needed),
  e.g. the kit's separate camera.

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
that contains an e-mail address, a local path or a string from `DENY_FILE`
(a private list kept outside the repository, such as your user name, host
name and e-mail address), and posts a short "withheld" note instead; that
commit is not reviewed again until a new commit is pushed. The path filter
fails closed, so reviews of path-handling code may be withheld too. Links in
a review are not removed, and `<` shows as `&lt;` inside code. Diffs over
`MAX_DIFF_BYTES` are cut at a line boundary and the review says it is
partial; a diff too large for GitHub gets a "skipped" note. `DRY_RUN=1`
prints instead of posting.
