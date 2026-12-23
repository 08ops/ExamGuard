#!/usr/bin/env bash
# Runs all of ExamGuard on this computer: the dashboard and the video analyser. No cloud needed.
#
#   deploy/one-computer/start.sh          the dashboard opens on this computer only
#   deploy/one-computer/start.sh --lan    other computers on the same network can open it too
#
# On Windows run it in Git Bash. The first run creates passwords in deploy/one-computer/.env and
# prints the admin login. Stop with Ctrl+C. Everything is kept in deploy/one-computer/data/.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
# Windows Python needs C:/... paths; elsewhere this changes nothing.
winpath() { (cd "$1" && (pwd -W 2>/dev/null || pwd)); }

HOST=127.0.0.1
[ "${1:-}" = "--lan" ] && HOST=0.0.0.0
PORT=${PORT:-8000}
DATA="$HERE/data"
mkdir -p "$DATA/models"

# ---- Python with the packages ExamGuard needs (the project's .venv if there is one)
PY=""
for p in "$ROOT/.venv/Scripts/python.exe" "$ROOT/.venv/bin/python" python3 python; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>/dev/null; then
    PY=$p; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer was not found. See deploy/one-computer/README.md." >&2; exit 1
fi
if ! "$PY" -c "import fastapi, sqlalchemy, uvicorn, ultralytics, cv2, yaml" 2>/dev/null; then
  cat >&2 <<EOF
Some Python packages are missing. Install them once (from the project folder):
  $PY -m pip install -r cloud/requirements.txt
  $PY -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # or the CUDA build for an NVIDIA card
  $PY -m pip install -r edge/requirements.txt
EOF
  exit 1
fi
if "$PY" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/api/health', timeout=2)" 2>/dev/null; then
  echo "Something is already running on port $PORT (is ExamGuard already started?). Stop it, or use PORT=8001 $0" >&2
  exit 1
fi

# ---- Passwords, created on the first run
ENV_FILE="$HERE/.env"
FIRST=""
if [ ! -f "$ENV_FILE" ]; then
  "$PY" - "$(winpath "$HERE")/.env" <<'PYEOF'
import secrets, sys
with open(sys.argv[1], "w", newline="\n") as f:
    f.write(
        "# ExamGuard on one computer. Keep this file private: it is never uploaded to GitHub.\n"
        "# ADMIN_PASSWORD is only used to create the admin account on the very first start.\n"
        f"ADMIN_PASSWORD={secrets.token_urlsafe(12)}\n"
        f"SECRET_KEY={secrets.token_urlsafe(48)}\n"
        f"ANALYSER_KEY=eg_{secrets.token_hex(4)}_{secrets.token_hex(20)}\n"
        "TIMEZONE=Africa/Accra\n"
        "\n"
        "# Logins of the school's cameras or recorder, used in camera addresses as ${CAM_USER} and ${CAM_PASS}.\n"
        "# Put the password in single quotes if it has special characters.\n"
        "# CAM_USER=admin\n"
        "# CAM_PASS='...'\n"
    )
PYEOF
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  FIRST=1
fi
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

# ---- AI models: the more accurate "s" models on an NVIDIA graphics card, the faster "n" models otherwise
if "$PY" -c "import sys, torch; sys.exit(not torch.cuda.is_available())" 2>/dev/null; then
  export EXAMGUARD_MODEL_SIZE=s EXAMGUARD_DEVICE=cuda:0
  HW="NVIDIA graphics card, small (s) models"
else
  export EXAMGUARD_MODEL_SIZE=n EXAMGUARD_DEVICE=cpu
  HW="processor (no NVIDIA graphics card found), nano (n) models"
fi
EXAMGUARD_MODELS="$(winpath "$DATA/models")"
export EXAMGUARD_MODELS

# ---- Start the dashboard, then the analyser
API_PID=""
AN_PID=""
cleanup() {
  trap - INT TERM EXIT
  echo
  echo "Stopping ExamGuard ..."
  [ -n "$AN_PID" ] && kill "$AN_PID" 2>/dev/null || true
  [ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

DATA_W=$(winpath "$DATA")
(cd "$ROOT/cloud" && DATA_DIR="$DATA_W/dashboard" INTERNAL_EDGE_KEY="$ANALYSER_KEY" INTERNAL_EDGE_NAME="This computer" \
   PUBLIC_URL="http://localhost:$PORT" exec "$PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT") \
  >"$DATA/dashboard.log" 2>&1 &
API_PID=$!

echo "Starting the dashboard ..."
for _ in $(seq 1 60); do
  "$PY" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/api/health', timeout=2)" 2>/dev/null && break
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "The dashboard did not start. The end of deploy/one-computer/data/dashboard.log:" >&2
    tail -n 20 "$DATA/dashboard.log" >&2
    exit 1
  fi
  sleep 1
done

(cd "$ROOT/edge" && CLOUD_URL="http://127.0.0.1:$PORT" EDGE_API_KEY="$ANALYSER_KEY" EDGE_DATA_DIR="$DATA_W/analyser" \
   exec "$PY" -m agent --config "$(winpath "$HERE")/analyser.yaml" --env-file "$(winpath "$HERE")/.env" run) \
  >"$DATA/analyser.log" 2>&1 &
AN_PID=$!

echo
echo "ExamGuard is running on this computer."
echo "  Dashboard   http://localhost:$PORT"
if [ -n "$FIRST" ]; then
  echo "  Sign in     admin / $ADMIN_PASSWORD   (write it down; change it in the dashboard)"
else
  echo "  Sign in     admin, with your password (the first one is in deploy/one-computer/.env)"
fi
if [ "$HOST" = "0.0.0.0" ]; then
  if command -v ipconfig >/dev/null 2>&1; then
    IPS=$(ipconfig | grep -a "IPv4" | sed 's/.*: //' | tr -d '\r')
  else
    IPS=$(hostname -I 2>/dev/null || true)
  fi
  for ip in $IPS; do echo "  On the network  http://$ip:$PORT"; done
  echo "  (If Windows asks whether to let Python through the firewall, allow it on private networks.)"
fi
echo "  Analysis    on this computer's $HW"
echo "  Logs        deploy/one-computer/data/dashboard.log and analyser.log"
echo
echo "Next: Rooms & cameras -> Add room (edge box: \"This computer\") -> Add camera -> Exams -> New exam."
echo "Press Ctrl+C to stop."

# Keep running until Ctrl+C, or until one part stops by itself.
set +e
wait -n "$API_PID" "$AN_PID"
echo
echo "A part of ExamGuard stopped unexpectedly. The ends of the logs:" >&2
tail -n 15 "$DATA/dashboard.log" "$DATA/analyser.log" >&2
exit 1
