# extracam

Shows the USB cameras in the browser, one tile per camera. It needs no arm,
so it works for the kit's separate camera as well as the gripper camera.

```
pip install opencv-python
python3 extracam/extracam.py      # open http://127.0.0.1:8010
```

Options: `--http 8011` for another port; `--builtin` to also show the laptop's
built-in camera (skipped by default).

Features:
- Finds the USB cameras and notices cameras being plugged in or out (within 2 s).
- Per camera: live picture, name, device, USB id, resolution, frames per second.
- Resolution 640×480, 1280×720 (default) or 1920×1080 (MJPEG from the camera).
- Click the picture for full screen; "Save snapshot" downloads the current frame.
- A camera is opened only while its picture is viewed (paused when the tab is
  hidden) and released about 5 s after, so other programs can use it.
- Only the page on this machine can read the cameras: requests must come from
  `localhost` (Host/Origin check), so other websites can't read them. A
  cross-site `<img>` is refused too (`Sec-Fetch-Site`), so another site can't
  switch a camera on (in browsers that send `Sec-Fetch-Site`; Safari added it
  in 16.4, see [MDN](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Sec-Fetch-Site)).

Camera detection uses Linux sysfs (`/sys/class/video4linux`); it is best
effort: a camera is skipped as built-in if its name contains "integrated",
"built-in" or "facetime". Not tested on macOS, where the camera listing would
need another method.

## Tested

On Linux (Ubuntu 22.04, Python 3.10, OpenCV 4.10) with the kit's separate
camera, measured on our hardware:

| | |
|---|---|
| Camera | UVC, USB id `32e6:9221`, product name "icspring camera" |
| Resolutions | 640×480, 1280×720, 1920×1080 (higher requests fall back to 1920×1080) |
| Frame rate | about 18 fps captured at 1920×1080; about 10 fps through the page at 1920×1080 (JPEG re-encoding) |

The gripper camera of the same kit (`32e6:9005`) only gives 640×480.
Checked: first picture after 0.65 s, resolution switch to 1920×1080, a
request with a foreign `Host` gets 403. The page's script passes `node --check`.
