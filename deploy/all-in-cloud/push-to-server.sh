#!/usr/bin/env bash
# Copies the committed code to the server and (re)starts ExamGuard there. Run it from your computer
# (Git Bash on Windows) inside the project:
#
#   deploy/all-in-cloud/push-to-server.sh azureuser@examguard-abc123.southafricanorth.cloudapp.azure.com
#
# The first run creates the server's passwords (.env) and prints the admin login. Later runs update
# the code and rebuild; the server's .env, mediamtx.yml, database and clips are kept.
# Only committed files are sent (git archive): commit your changes first.
set -euo pipefail

TARGET=${1:?usage: push-to-server.sh user@server [domain]}
HOST=${TARGET#*@}
DOMAIN=${2:-$HOST}
TIMEZONE=${TIMEZONE:-Africa/Accra}
cd "$(git rev-parse --show-toplevel)"

if [ -n "$(git status --porcelain)" ]; then
  echo "Note: you have uncommitted changes; only committed code is sent." >&2
fi

echo "Waiting for the server to finish its first-boot setup ..."
ssh -o StrictHostKeyChecking=accept-new "$TARGET" 'cloud-init status --wait >/dev/null 2>&1 || true; command -v docker >/dev/null'

echo "Sending code ($(git rev-parse --short HEAD)) ..."
git archive --format=tar HEAD | ssh "$TARGET" 'mkdir -p ~/examguard && tar -x -C ~/examguard'

echo "Starting ExamGuard (the first build takes 5-15 minutes) ..."
# "sg docker" runs with the docker group even in the first SSH session after it was added.
ssh "$TARGET" "cd ~/examguard/deploy/all-in-cloud && chmod +x setup.sh && \
  DOMAIN='$DOMAIN' TIMEZONE='$TIMEZONE' sg docker -c './setup.sh --yes'"
