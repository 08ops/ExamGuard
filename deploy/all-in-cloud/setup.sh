#!/usr/bin/env bash
# First-time setup of an all-in-cloud ExamGuard server (Ubuntu with Docker).
#
#   ./setup.sh                      asks for the web address and time zone
#   DOMAIN=exams.example.edu TIMEZONE=Africa/Accra ./setup.sh --yes      no questions
#
# It writes .env and mediamtx.yml with fresh random passwords (never overwrites an existing .env),
# then builds and starts everything with Docker Compose. Run it again any time: it only starts
# what is missing.
set -euo pipefail
cd "$(dirname "$0")"

ASSUME_YES=false
START=true
for arg in "$@"; do
  case "$arg" in
    --yes|-y) ASSUME_YES=true ;;
    --no-start) START=false ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

rand() {  # rand LENGTH -> letters and digits only (safe in URLs, YAML and .env)
  python3 -c "import secrets,string,sys;a=string.ascii_letters+string.digits;print(''.join(secrets.choice(a) for _ in range(int(sys.argv[1]))))" "$1"
}

ask() {  # ask VAR "question" "default"
  local var=$1 question=$2 default=$3 value=${!1:-}
  if [ -z "$value" ]; then
    if $ASSUME_YES; then
      value=$default
    else
      read -r -p "$question [$default]: " value
      value=${value:-$default}
    fi
  fi
  printf -v "$var" '%s' "$value"
}

command -v docker >/dev/null || { echo "Docker is not installed. See README.md in this folder." >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is missing (apt install docker-compose-v2)." >&2; exit 1; }

if [ ! -f .env ]; then
  guess=$(curl -s -m 3 -H Metadata:true \
    "http://169.254.169.254/metadata/instance/network/interface/0/ipv4/ipAddress/0/publicIpAddress?api-version=2021-02-01&format=text" || true)
  ask DOMAIN "Web address of the dashboard (a DNS name pointing at this server)" "${guess:-exams.example.edu}"
  ask TIMEZONE "Time zone of the exam timetable" "Africa/Accra"
  ADMIN_PASSWORD=${ADMIN_PASSWORD:-$(rand 16)}

  umask 077
  cat > .env <<EOF
# Created by setup.sh on $(date -u +%Y-%m-%dT%H:%MZ). Keep this file private.
DOMAIN=$DOMAIN
PUBLIC_URL=https://$DOMAIN
TIMEZONE=$TIMEZONE

# First admin account (used only when the database is empty)
ADMIN_USERNAME=admin
ADMIN_PASSWORD=$ADMIN_PASSWORD

POSTGRES_PASSWORD=$(rand 32)
SECRET_KEY=$(rand 48)

# The analyser's API key (the dashboard creates the matching "Cloud analyser" edge box itself)
ANALYSER_KEY=eg_$(rand 8 | tr 'A-Z' 'a-z')_$(rand 40)

# Stream receiver logins
STREAM_PUBLISH_PASS=$(rand 24)
STREAM_READ_PASS=$(rand 24)
SRT_PASSPHRASE=$(rand 32)

# Clips are deleted after these periods (event records are kept)
RETENTION_DAYS_UNCONFIRMED=30
RETENTION_DAYS_CONFIRMED=365
REPORT_GRACE_MINUTES=15

# Optional: e-mail invigilators when a report is ready
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=examguard@$DOMAIN
EOF
  echo "Wrote .env"
fi

set -a; . ./.env; set +a

if [ ! -f mediamtx.yml ]; then
  umask 077
  sed -e "s/__PUBLISH_PASS__/$STREAM_PUBLISH_PASS/" -e "s/__READ_PASS__/$STREAM_READ_PASS/" \
      -e "s/__SRT_PASSPHRASE__/$SRT_PASSPHRASE/" mediamtx.template.yml > mediamtx.yml
  chmod 644 mediamtx.yml   # read by the MediaMTX container
  echo "Wrote mediamtx.yml"
fi
mkdir -p videos

if $START; then
  docker compose up -d --build
fi

cat <<EOF

ExamGuard is set up.

  Dashboard   https://$DOMAIN   (user: admin, password: $ADMIN_PASSWORD
              - only if this is the first start; change it after signing in)

  Send a camera's video to the server (replace ROOM-CAMERA, e.g. lt1-front):
    SRT, encrypted:  srt://$DOMAIN:8890?streamid=publish:ROOM-CAMERA:publisher:$STREAM_PUBLISH_PASS&passphrase=$SRT_PASSPHRASE&pkt_size=1316
    RTSP (testing, TCP only - ffmpeg: -rtsp_transport tcp):
                     rtsp://publisher:$STREAM_PUBLISH_PASS@$DOMAIN:8554/ROOM-CAMERA

  In the dashboard, give that camera the address:
    rtsp://\${STREAM_READ_USER}:\${STREAM_READ_PASS}@streams:8554/ROOM-CAMERA

  Demo without a camera:
    docker compose run --rm -w /models --entrypoint python analyser /app/tools/make_synthetic_video.py /videos/demo.mp4
    then use the camera address  file:/videos/demo.mp4

All passwords are in $(pwd)/.env
EOF
