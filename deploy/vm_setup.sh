#!/usr/bin/env bash
# Compute Engine path for Migration Copilot: one VM running the same compose.yaml as local.
#
# UNTESTED. This script has never been run against Google Cloud; every result in this
# repository comes from a local Docker Desktop host. Read it before using it.
#
# Usage (from a machine with gcloud authenticated and a filled-in .env next to compose.yaml):
#   PROJECT=my-project ZONE=us-central1-a deploy/vm_setup.sh
#
# What it does:
#   1. creates an e2-standard-2 Debian 12 VM with a 30 GB balanced persistent disk
#      (no external port opened except SSH);
#   2. installs Docker Engine and the Compose plugin on it;
#   3. copies the repository (without .git, .venv, data, caches) and .env to the VM;
#   4. pulls postgres:16 and runs `docker compose up -d --build`.
# The app listens on 127.0.0.1:8000 on the VM; reach it with an SSH tunnel:
#   gcloud compute ssh copilot-vm --zone "$ZONE" -- -L 8000:127.0.0.1:8000
set -euo pipefail

: "${PROJECT:?set PROJECT}" "${ZONE:=us-central1-a}" "${VM:=copilot-vm}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[[ -f "$ROOT/.env" ]] || { echo "missing $ROOT/.env" >&2; exit 1; }

gcloud compute instances create "$VM" --project "$PROJECT" --zone "$ZONE" \
  --machine-type e2-standard-2 --image-family debian-12 --image-project debian-cloud \
  --boot-disk-size 30GB --boot-disk-type pd-balanced

gcloud compute ssh "$VM" --project "$PROJECT" --zone "$ZONE" --command '
  set -euo pipefail
  sudo apt-get update -y && sudo apt-get install -y ca-certificates curl
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update -y && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
  sudo usermod -aG docker "$USER"
  mkdir -p ~/migration-copilot'

tar -C "$ROOT" --exclude .git --exclude .venv --exclude data --exclude .llm_cache --exclude __pycache__ -czf - . \
  | gcloud compute ssh "$VM" --project "$PROJECT" --zone "$ZONE" --command 'tar -C ~/migration-copilot -xzf -'

gcloud compute ssh "$VM" --project "$PROJECT" --zone "$ZONE" --command '
  cd ~/migration-copilot && sudo docker pull postgres:16 && sudo docker compose up -d --build &&
  sleep 10 && curl -fsS http://127.0.0.1:8000/healthz'
