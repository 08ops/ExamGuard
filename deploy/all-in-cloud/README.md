# ExamGuard with everything in the cloud

One cloud server runs the whole system:

```
 Campus / anywhere                         Cloud server (Azure VM, Docker)
┌──────────────────────────┐            ┌───────────────────────────────────────────────┐
│ IP cameras / NVR         │   SRT      │ streams   (MediaMTX)  receives live video     │
│   └─ relay or VPN  ──────┼──────────► │ analyser  (edge agent) watches exams, flags   │
│ test webcam (laptop) ────┼──────────► │ api       dashboard, timetable, reports       │
└──────────────────────────┘ 8890/udp   │ db        PostgreSQL                          │
                                        │ caddy     HTTPS for the dashboard             │
     Invigilators' browsers ──HTTPS───► └───────────────────────────────────────────────┘
```

Compared with the on-campus design in the main README, nothing needs installing on campus for the
demo. The trade-offs:

| | On-campus edge box (main README) | Everything in the cloud (this folder) |
|---|---|---|
| Campus internet upload | Only short flagged clips | **Live video of every camera during exams**: about 2–4 Mbit/s per 1080p camera, 0.5–1 Mbit/s on a sub-stream |
| Hardware on campus | One PC per building | None for the demo. Real cameras still need a way out of the campus network (see below) |
| Where live video goes | Stays on campus | Leaves campus (encrypted with SRT). Update the privacy notice (docs/PRIVACY_AND_POLICY.md) |
| Cloud cost | Small VM | Bigger VM, CPU-heavy while exams run |

## 1. Create the server on Azure (about 10 minutes)

1. Sign in at <https://portal.azure.com>, then open **Cloud Shell** (the `>_` icon at the top) and
   choose **Bash**. If it asks about storage, **No storage account required** is fine.
2. Download the project into Cloud Shell:

   ```bash
   git clone https://github.com/08ops/ExamGuard.git
   ```

   (Or upload `azure-create-vm.sh` from this folder with **Manage files → Upload**.)
3. Run the script. To be able to log in from your own computer too, give it your computer's public
   SSH key (on Windows: the one line in `C:\Users\<you>\.ssh\id_ed25519.pub`):

   ```bash
   SSH_PUBLIC_KEY="ssh-ed25519 AAAA...rest of the line..." bash ExamGuard/deploy/all-in-cloud/azure-create-vm.sh
   ```

   It prints the server's web address, for example `examguard-1a2b3c.southafricanorth.cloudapp.azure.com`.

Size and cost. Analysing one frame (pose + objects, nano models) takes about 0.4 s at `imgsz: 640`
and 0.7 s at `imgsz: 960` on 2 CPU cores (measured on an Intel i7-8750H; cloud vCPUs are similar or
slower). Each camera needs that work 1–2 times per second while its exam runs, so:

| Cameras analysed at the same time | Azure size | Notes |
|---|---|---|
| Demo, 1 camera | `Standard_B2ms` (2 vCPU, 8 GB), the default | Burstable: fine for short tests; a long exam at full load uses up its CPU credits and slows down |
| 2–3 cameras | `Standard_D4s_v5` (4 vCPU, 16 GB) | Set `imgsz: 640` in `analyser.yaml` |
| 4+ cameras | A GPU VM, e.g. `Standard_NC4as_T4_v3` | Needs a GPU quota request in Azure; use `Dockerfile.gpu`, `device: cuda:0` and the "s" models |

Check prices for your region in the Azure pricing calculator. **Stop the VM when you are not using
it** (`az vm deallocate -g examguard-rg -n examguard-vm`): a stopped (deallocated) VM costs only its disk.

## 2. Put ExamGuard on it

From the project folder on your computer, in **Git Bash**:

```bash
deploy/all-in-cloud/push-to-server.sh azureuser@<web address from step 1>
```

The first run builds everything (5–15 minutes) and prints the **admin password** and the addresses
for sending video. All passwords are kept on the server in `~/examguard/deploy/all-in-cloud/.env`.
Run the same command again after changing and committing code.

Then open `https://<web address>`, sign in as `admin`, and change the password (top right).

## 3. Demo without cameras

On the server (`ssh azureuser@<web address>`):

```bash
cd ~/examguard/deploy/all-in-cloud
docker compose run --rm -w /models --entrypoint python analyser /app/tools/make_synthetic_video.py /videos/demo.mp4
```

In the dashboard:

1. **Rooms & cameras → Add room**, e.g. `LT1`, and choose the edge box **Cloud analyser**.
2. **Add camera** with the stream address `file:/videos/demo.mp4`. It plays in a loop like a live camera.
3. **Exams → New exam** in LT1 starting in 2 minutes and lasting about 15 minutes.

The **Edge boxes** page shows the camera going active. The first 3 minutes map the seats. About
15 minutes after the exam window closes, the report has the flags with clips. The demo video
contains a student who leaves and comes back, and a covered camera.

## 4. Your laptop webcam as a live camera

Install ffmpeg on the laptop (`winget install Gyan.FFmpeg`, then open a new terminal) and list the
camera's name:

```powershell
ffmpeg -list_devices true -f dshow -i dummy
```

Send it to the server (the values come from the server's `.env` / the setup output):

```powershell
ffmpeg -f dshow -i video="Integrated Webcam" -c:v libx264 -preset veryfast -tune zerolatency -g 30 -b:v 1500k `
  -f mpegts "srt://<web address>:8890?streamid=publish:lt1-webcam:publisher:<STREAM_PUBLISH_PASS>&passphrase=<SRT_PASSPHRASE>&pkt_size=1316"
```

In the dashboard, add a camera with the address

```
rtsp://${STREAM_READ_USER}:${STREAM_READ_PASS}@streams:8554/lt1-webcam
```

Write `${STREAM_READ_USER}` and `${STREAM_READ_PASS}` literally: the analyser fills them in, so the
stream password is never stored in the database.

## 5. Real campus cameras

Campus cameras sit on a private network that the cloud cannot reach directly. Choose one:

- **A relay PC on campus (simplest):** any always-on computer on the camera network runs one ffmpeg
  per camera that pulls the camera's RTSP stream and pushes it to the server over SRT:

  ```bash
  ffmpeg -rtsp_transport tcp -i "rtsp://viewer:PASS@192.168.10.31:554/Streaming/Channels/102" -c copy \
    -f mpegts "srt://<web address>:8890?streamid=publish:lt1-front:publisher:<STREAM_PUBLISH_PASS>&passphrase=<SRT_PASSPHRASE>&pkt_size=1316"
  ```

  `-c copy` sends the camera's own H.264 without re-encoding, so a small PC can relay many cameras.
  Use the camera's sub-stream (`102`) if the campus upload is limited.
- **Cameras that push video themselves:** some IP cameras and NVRs can send SRT or RTMP to a server.
  Point them at the stream receiver (enable `rtmp` in `mediamtx.yml` and open port 1935 for RTMP).
- **A VPN between campus and Azure** (campus IT): the analyser then reads the cameras' normal
  addresses (`rtsp://${CAM_USER}:${CAM_PASS}@192.168.10.31:554/...`). Add `CAM_USER`/`CAM_PASS` to the
  analyser's `environment:` in `docker-compose.yml`.

Never expose cameras or the NVR directly to the internet with port forwarding.

## Day-to-day commands (on the server)

```bash
cd ~/examguard/deploy/all-in-cloud
docker compose ps                     # what is running
docker compose logs -f analyser       # what the analyser is doing
docker compose logs -f streams        # who is sending video
docker compose restart analyser       # after changing analyser.yaml
docker compose down                   # stop everything (data is kept)
```

Back up the database:
`docker compose exec db pg_dump -U examguard examguard > backup-$(date +%F).sql`.
