# ExamGuard

Switches your existing security cameras into **exam mode** whenever the timetable says an exam
is running in that room. During the window it watches for signs of exam malpractice. Afterwards it
gives invigilators a **review report**: short video clips of each flagged moment, grouped by seat,
for a person to confirm or dismiss.

Flags are prompts for human review. The software never decides that a student cheated.

```
 Campus network                                         Cloud (any small VM)
┌──────────────────────────────────────────┐        ┌───────────────────────────────────┐
│ IP cameras ─┐                            │        │ Dashboard + API (FastAPI)         │
│ DVR/NVR ────┼─RTSP─► Edge box            │ HTTPS  │  • rooms, cameras, timetable      │
│ (analog via │        • follows timetable ├───────►│  • receives flags + clips         │
│  capture    │        • pose + object AI  │◄───────┤  • review reports, CSV export     │
│  card) ─────┘        • behaviour rules   │schedule│  • audit log, clip retention      │
│                      • records clips     │        │ PostgreSQL · Caddy (auto HTTPS)   │
│                      • offline outbox    │        └───────────────────────────────────┘
└──────────────────────────────────────────┘
```

Video stays on campus. Only flagged clips of a few seconds are uploaded, so the internet link only needs to carry those clips, not live video. If the internet drops during an exam, the edge box keeps working from its cached timetable and uploads everything later.

## What it flags

| Flag | How it is detected | Default severity |
|---|---|---|
| Phone in hand / in use | Phone detected at a student's hands or desk in ≥40 % of frames over 3 s | high |
| Other electronic device | Laptop/tablet at a seat for ≥6 s | medium |
| Sustained look toward neighbour | Head turned well past the student's *own* normal posture for ≥4 s (front/side cameras) | medium |
| Repeated glances sideways | ≥4 short glances within 60 s | medium |
| Heads close together | Two neighbours' heads at <55 % of their normal distance for ≥3 s | medium |
| Hand into neighbour's space | A wrist past 70 % of the way to the next seat for ≥1 s (possible passing of notes) | medium |
| Stood up / left seat | Away from the seat ≥10 s (or seat empty ≥60 s) **and came back** | low |
| Person at unregistered position | Someone settles at a new spot 20+ min into the exam | low |
| Camera blocked or moved | Image dark, covered, blurred or suddenly different for ≥5 s | high |
| Camera feed lost | Stream down ≥20 s (shown as a coverage gap) | medium |

How it works: at the start of each exam the edge box maps **seats** (people who stay still are
treated as seated) and numbers them by row from the front of the room (`R1-S01`, `R1-S02`, …).
Each student is compared with their own normal posture, so a student who naturally sits at an
angle is not flagged for it. The report lists seats in the order they should be reviewed, and every
flag comes with a clip showing the seat in a red box. Students are not identified by face; the
invigilator matches seat numbers to the seating plan.

## Repository layout

```
cloud/            FastAPI service + dashboard (cloud/app/static)
  tests/          API tests
edge/             edge agent (python -m agent)
  agent/          camera input, YOLO detection, behaviour rules, clips, uploader
  tests/          rule tests on synthetic data + a synthetic test video generator
deploy/cloud/     docker compose for the cloud VM (Postgres + Caddy HTTPS)
deploy/all-in-cloud/  everything on one cloud server, incl. the analyser and a stream receiver (Azure scripts)
docs/             CAMERAS.md, TUNING.md, PRIVACY_AND_POLICY.md
```

## Quick start on one computer (to try it)

```bash
# 1. Cloud service
cd cloud
pip install -r requirements-dev.txt
ADMIN_PASSWORD=adminpass123 uvicorn app.main:app --port 8000
# open http://localhost:8000 and sign in as admin
```

In the dashboard: **Edge boxes → Add edge box** (copy the key) → **Rooms & cameras → Add room**
(choose that edge box) → **Add camera** → **Exams → New exam** starting in a few minutes.

```bash
# 2. Edge agent (another terminal)
cd edge
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
cp config.example.yaml config.yaml          # set models to yolo11n*.pt for a laptop
printf 'CLOUD_URL=http://localhost:8000\nEDGE_API_KEY=<key>\nCAM_USER=...\nCAM_PASS=...\n' > .env
python -m agent probe 'rtsp://${CAM_USER}:${CAM_PASS}@192.168.1.64:554/Streaming/Channels/101'
python -m agent run
```

No camera at hand? Generate a test video (`python tests/make_synthetic_video.py test.mp4`) and use
`file:/full/path/test.mp4` as the camera source; it plays in a loop like a live camera.

## Production deployment

There are three ways to deploy:

- **Everything on one computer, no cloud** ([deploy/one-computer/](deploy/one-computer/README.md)):
  one command starts the dashboard and the video analyser on a laptop or a campus PC. On the campus
  network it reads the CCTV recorder directly and video never leaves campus. Good for trying
  ExamGuard and for a pilot.
- **Everything in the cloud** ([deploy/all-in-cloud/](deploy/all-in-cloud/README.md)): one cloud
  server (scripts included for Microsoft Azure) runs the dashboard, the database, the video analyser
  and a stream receiver. Cameras send their live video to it. Nothing to install on campus for a
  demo, but campus internet must carry live video during exams, and live video leaves campus.
- **Cloud dashboard + edge box on campus** (below): video stays on campus and only flagged clips
  are uploaded.

### Cloud (dashboard + API)

Any Linux VM with 2 vCPU / 4 GB RAM and Docker (AWS, Azure, GCP, DigitalOcean, or a university
server reachable over HTTPS). Storage: about 1–3 MB per flag clip.

```bash
cd deploy/cloud
cp .env.example .env        # set DOMAIN, passwords, TIMEZONE, retention, SMTP
docker compose up -d --build
```

Point the domain's DNS at the VM first: Caddy obtains the HTTPS certificate automatically.

### Edge box (on campus)

One box per building, or one box for several, on the same network as the cameras/NVRs.

| Cameras analysed at the same time | Suggested hardware |
|---|---|
| 1–3 | Mini PC, recent Intel Core i5/i7 or Ryzen, 16 GB RAM (CPU image, `yolo11s`, `imgsz: 960`) |
| 4–12 | PC with an NVIDIA RTX 3060/4060 (GPU image, `yolo11s`/`m`, `imgsz: 1280`) |
| 4–8, low power | NVIDIA Jetson Orin NX/AGX (`Dockerfile.gpu` with the Jetson base image) |
| 12+ | Server GPU (RTX 4090/L4) or several edge boxes |

Only rooms with an exam running are analysed, so size for the busiest exam slot, not the total
number of cameras.

```bash
cd edge
cp .env.example .env && cp config.example.yaml config.yaml    # paste the key from the dashboard
docker compose up -d --build
docker compose logs -f
```

Keep the box's clock synchronised (NTP): exam mode starts and stops on time only if the clock is right.

## Day-to-day use

1. **Before the exam period:** import the exam timetable (`Exams → Import timetable CSV`, template
   provided) or add exams one by one. Each exam has a room, a start and end time, and how many
   minutes before and after to keep exam mode on.
2. **During the exam:** nothing to do. Cameras in that room switch to exam mode on their own. The
   Edge boxes page shows each camera's status live.
3. **After the exam:** the report becomes ready a few minutes after the window closes (invigilators
   can be e-mailed). Open it, start from the top of **Seats to review first**, watch each clip and
   press **Confirm** or **Dismiss** with a note (keyboard: `C`, `D`, `→`). Export CSV for the
   exams office.

## Tuning before the first real exam

Record 20–30 minutes from each camera during a mock exam or a normal class, then run:

```bash
python -m agent replay mock_LT1.mp4 --view front --debug-video --out mock_LT1
```

`mock_LT1/debug.mp4` shows every detection, the seat numbers and the head-turn values;
`events.jsonl` + `clips/` show what would have been flagged. Adjust thresholds (see
`docs/TUNING.md`) per camera in the dashboard until the flags match what a person would want to
look at. Most halls need an **ignore zone** for the invigilators' desk and the aisles.

## Known limits

- Detection is only as good as the view: students hidden behind others, very small in the frame, or
  in poor light will be missed. Cameras facing students from the front, mounted high, work best.
- Phones are small; at the back of a large hall they may be missed unless `imgsz: 1280` and
  `tiles: [2, 2]` are used (more compute). Calculators can be mistaken for phones; if calculators
  are allowed, raise the phone thresholds or train a model with a calculator class.
- Earpieces, smartwatches, crib notes on the body and whispering without movement are not detected
  by the general models; they need a custom-trained object model (`models.objects`), or the
  invigilators.
- Passing between rows (forward/backward) is harder to see than sideways reaching and is not
  flagged separately.
- People who look away to think or stretch will sometimes be flagged. That is why every flag goes
  to a person for review.

## Responsible use

Read `docs/PRIVACY_AND_POLICY.md` before going live. In short: tell students in writing and with
signs; keep a human decision on every flag; limit access; keep clips only as long as the policy
says (automatic retention is built in); give students a way to see and contest the evidence; and
check your national data-protection law.

## Licences

ExamGuard's own code is yours to adapt. The detection models and the `ultralytics` package are
licensed **AGPL-3.0** by Ultralytics. Internal use at your institution is fine; if you distribute or
sell ExamGuard, either release your changes under AGPL-3.0 or buy an Ultralytics Enterprise licence.

## Tests

```bash
cd cloud && python -m pytest -q        # API: timetable, edge auth, events, media, review, CSV import
cd edge  && python -m pytest -q        # behaviour rules on synthetic students
```
