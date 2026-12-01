#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
compose=(docker compose -f docker-compose.yml -f docker-compose.benchmark.yml)
command=${1:-quick}
if [[ $# -gt 0 ]]; then shift; fi
case "$command" in
  analyse)
    "${compose[@]}" run --rm --no-deps --build analysis python -m benchmarks.analyse_results "$@"
    if [[ $# -eq 0 && -n $(docker compose ps -q api) ]]; then
      docker compose cp results/processed/. api:/app/results/processed
    fi
    ;;
  reliability|quick|full|custom|persistence|events)
    docker compose build api redis
    commit=$(git rev-parse HEAD)
    if [[ "$command" == reliability ]]; then
      module_args=(benchmarks.run_reliability_tests)
    else
      module_args=(benchmarks.run_experiments --preset "$command")
    fi
    "${compose[@]}" run --rm --no-deps --build -e "AUCTIONLAB_GIT_COMMIT=$commit" \
      benchmark python -m "${module_args[@]}" "$@"
    ;;
  *)
    echo 'Usage: scripts/research.sh {quick|full|custom|persistence|events|reliability|analyse} [options]' >&2
    exit 2
    ;;
esac
