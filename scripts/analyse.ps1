. "$PSScriptRoot/compose.ps1"
Invoke-Compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build analysis
$apiContainer = docker compose ps -q api
if ($apiContainer -and $LASTEXITCODE -eq 0) {
    Invoke-Compose cp results/processed/. api:/app/results/processed
}
