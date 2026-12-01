param(
    [string]$Results = 'results',
    [ValidateRange(0.1,86400000)][double]$P95LimitMs
)
. "$PSScriptRoot/compose.ps1"
$path = (Resolve-Path -LiteralPath $Results -Relative).Replace('\', '/')
if ($path -ne './results' -and -not $path.StartsWith('./results/')) {
    throw 'Choose a results folder under the repository results directory.'
}
$flags = @('--results', $path)
if (-not $PSBoundParameters.ContainsKey('P95LimitMs')) {
    $suite = Join-Path $path 'suite.json'
    if (Test-Path -LiteralPath $suite) {
        $suiteLimit = (Get-Content -LiteralPath $suite -Raw | ConvertFrom-Json).p95_limit_ms
        if ($null -ne $suiteLimit) { $P95LimitMs = $suiteLimit }
    }
}
if ($P95LimitMs) { $flags += @('--p95-limit-ms', $P95LimitMs.ToString([cultureinfo]::InvariantCulture)) }
Invoke-Compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build analysis python -m benchmarks.analyse_results @flags
if ($path -ne './results') { return }
$apiContainer = docker compose ps -q api
if ($apiContainer -and $LASTEXITCODE -eq 0) {
    Invoke-Compose cp results/processed/. api:/app/results/processed
}
