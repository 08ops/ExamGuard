# ExamGuard on one computer (no cloud)

Everything runs on one computer: the dashboard, the database and the video analyser. Put that
computer on the campus network and it reads the school's CCTV recorder directly, so no cloud
server, VPN or relay is needed, and student video never leaves campus.

Good for: trying ExamGuard on a laptop, a pilot in one exam hall, or a school that prefers its
own server to a cloud one.

## What you need

- A computer with Python 3.10 or newer. An NVIDIA graphics card makes the analysis faster and lets
  one computer watch more cameras (see the sizing table in the main [README](../../README.md#edge-box-on-campus)).
- The Python packages, installed once from the project folder:

  ```bash
  python -m pip install -r cloud/requirements.txt
  python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # or the CUDA build for NVIDIA
  python -m pip install -r edge/requirements.txt
  ```

- On Windows: Git Bash (it comes with Git for Windows) to run the start script.
- Internet once, when the first exam starts: the AI models (about 10–40 MB) are downloaded then.

## Start it

```bash
deploy/one-computer/start.sh
```

The first start creates `deploy/one-computer/.env` with new passwords and prints the admin login.
Open <http://localhost:8000> and sign in. Press **Ctrl+C** in the terminal to stop ExamGuard.

To let other computers on the same network (invigilators, the exams office) open the dashboard:

```bash
deploy/one-computer/start.sh --lan
```

It prints the address to use, for example `http://192.168.1.20:8000`. That address uses plain
HTTP, so use it only on a network you trust.

## Set up a room, a camera and an exam

1. **Rooms & cameras → Add room.** For "Edge box that analyses it" choose **This computer**.
2. **Add camera.** The stream address depends on the camera:

   | Camera | Stream address |
   |---|---|
   | This laptop's webcam | `usb:0` |
   | A phone on the same Wi-Fi, with an app that shares its camera (e.g. "IP Webcam" on Android) | the address the app shows, e.g. `http://192.168.1.35:8080/video` |
   | The school's CCTV recorder (Hikvision, Dahua, ...) | use the form's helper, e.g. `rtsp://${CAM_USER}:${CAM_PASS}@192.168.1.64:554/Streaming/Channels/101` |
   | A recorded video (plays in a loop like a live camera) | `file:C:/path/to/video.mp4` |

   For CCTV, put the recorder's login in `deploy/one-computer/.env` as `CAM_USER=...` and
   `CAM_PASS='...'`, then restart. Passwords stay in that file and never go into the dashboard.
3. **Exams → New exam** in that room, starting in a few minutes. The analyser switches the camera
   into exam mode on time. The first 3 minutes map where everyone sits, then flags start to appear.
4. After the exam (plus 15 minutes), the report is ready under **Exams → Past**.

## Where things are

| What | Where |
|---|---|
| Passwords and camera logins | `deploy/one-computer/.env` |
| Database, clips and snapshots | `deploy/one-computer/data/dashboard/` |
| Analyser queue (survives restarts) | `deploy/one-computer/data/analyser/` |
| AI models | `deploy/one-computer/data/models/` |
| Logs | `deploy/one-computer/data/dashboard.log`, `analyser.log` |

None of these are uploaded to GitHub (they are listed in `.gitignore`). Back up `data/` and `.env`
together if the data matters.

## Limits

- ExamGuard runs only while this computer is on and the script is running. For real exams use a
  computer that stays on, with its clock set automatically (exam mode starts on its clock).
- Moving to a cloud server later: see [deploy/all-in-cloud](../all-in-cloud/README.md). The rooms
  and exams are set up again there; the code is the same.
