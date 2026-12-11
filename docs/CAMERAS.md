# Connecting cameras

ExamGuard reads cameras over **RTSP**, the standard stream nearly every IP camera and every modern
DVR/NVR provides. It reads the stream; it never changes the camera's or recorder's settings or
interrupts your normal CCTV recording.

## Passwords stay on the edge box

In the dashboard, write camera addresses with variables, for example

```
rtsp://${CAM_USER}:${CAM_PASS}@192.168.10.31:554/Streaming/Channels/101
```

and put `CAM_USER=...` / `CAM_PASS=...` in the edge box's `.env`. The cloud only stores the
variable names. Create a **view-only user** on each camera/NVR for ExamGuard instead of reusing the
admin account.

## Address patterns

The dashboard's camera form has a builder for these.

| Equipment | Main stream | Notes |
|---|---|---|
| Hikvision IP camera | `rtsp://U:P@IP:554/Streaming/Channels/101` | `102` = sub-stream |
| Hikvision DVR/NVR, input *n* | `rtsp://U:P@IP:554/Streaming/Channels/n01` | channel 4 → `401`; `n02` = sub |
| Dahua camera / DVR / NVR | `rtsp://U:P@IP:554/cam/realmonitor?channel=n&subtype=0` | `subtype=1` = sub |
| Uniview | `rtsp://U:P@IP:554/unicast/cn/s0/live` | `s1` = sub |
| Axis | `rtsp://U:P@IP/axis-media/media.amp` | |
| Other ONVIF cameras | ask ONVIF Device Manager (free) for the stream URI | |
| USB / HDMI capture card | `usb:0` | second card `usb:1` |
| Recorded file (testing) | `file:/full/path/video.mp4` | loops like a live camera |

Test from the edge box before the exam period:

```bash
docker compose run --rm edge probe 'rtsp://${CAM_USER}:${CAM_PASS}@192.168.10.31:554/Streaming/Channels/101'
# -> resolution, fps, and probe.jpg with one frame
```

## Analog CCTV

Analog (CVBS/AHD/TVI/CVI) cameras go into a DVR. Use the **DVR's RTSP stream per channel** (the
Hikvision/Dahua rows above work for most DVRs, including many rebranded ones). Very old DVRs with no
RTSP can be connected with an HDMI-to-USB capture card from the DVR's monitor output (`usb:0`), but
that gives one mixed picture. Analog cameras are often 720×576 or 960×1080. That is enough for
small rooms, but too few pixels to see phones at the back of a large hall.

## Which stream to use

- Use the **main stream** when it is 1080p (1920×1080) or 4 MP (2560×1440). The detector needs pixels on
  faces and hands.
- If the box struggles with many 4K/8 MP cameras, set the camera's main stream to 4 MP or use a
  1080p sub-stream.
- 10–15 fps from the camera is plenty; ExamGuard analyses 3 frames per second and records clips at 8.

## Placement that works

- **Front of the room, high, looking down at the students** (2.5–3.5 m, tilted ~30°) is best: faces,
  hands and desks are visible, and rows overlap less.
- One camera should cover at most ~8 rows deep. Large halls need 2–4 cameras; overlapping views are
  fine (each camera numbers its own seats).
- Rear cameras still detect phones, leaving seats, reaching and leaning, but not head turns (set the
  camera's view to *back*).
- Avoid backlight from windows behind the students; keep the hall lights on.
- Mark the invigilators' desk, doorways and main aisles as **ignore zones** so walking staff are not
  mapped as seats (camera settings → `ignore_zones`, see TUNING.md).
