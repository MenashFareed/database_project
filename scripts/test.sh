#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
project="auctionlab-test-$(openssl rand -hex 6)"
export APP_MODE=testing APP_PORT=0 API_PORT=0
compose=(docker compose -p "$project" -f docker-compose.yml -f docker-compose.test.yml)
trap '"${compose[@]}" --profile test down --volumes' EXIT
service=test
if [[ ${1:-} == --browser ]]; then
    service=browser-test
fi
"${compose[@]}" run --build --rm "$service"
