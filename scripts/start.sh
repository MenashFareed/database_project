#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose version
docker info --format '{{.ServerVersion}}'
[[ -e .env ]] || cp .env.example .env
docker compose up --build -d --wait --wait-timeout 180
docker compose ps
