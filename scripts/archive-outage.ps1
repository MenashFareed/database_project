param(
    [ValidateSet('redis','postgres')][string]$Engine = 'redis',
    [switch]$Reconnect,
    [ValidateRange(1,300)][int]$ReconnectDelay = 12,
    [ValidateRange(1,1000)][int]$Rate = 400,
    [ValidateRange(1,600)][int]$Seconds = 120,
    [ValidateRange(1,300)][int]$StopAt = 30,
    [ValidateRange(1,300)][int]$Outage = 30,
    [ValidateRange(1,1000)][int]$Auctions = 1000,
    [ValidateRange(1,24)][int]$Watchers = 20,
    [ValidateRange(1,20)][int]$Repetitions = 2,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'archive-outage'
)
. "$PSScriptRoot/compose.ps1"
if ($Reconnect -and $PSBoundParameters.ContainsKey('Engine')) { throw 'Reconnect runs all three delivery modes.' }
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the checkout.' }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
New-Item -ItemType Directory -Path $root | Out-Null
git diff HEAD --binary "--output=$root/source.patch"
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
Copy-Item -LiteralPath 'benchmarks/run_archive_outage.py','benchmarks/outage_reconnect.py','scripts/archive-outage.ps1' -Destination $root
$flags = @('--rate', $Rate, '--seconds', $Seconds, '--stop-at', $StopAt, '--outage', $Outage,
    '--auctions', $Auctions, '--watchers', $Watchers, '--repetitions', $Repetitions, '--output', "$root/raw")
if ($Reconnect) { $flags += @('--reconnect', '--reconnect-delay', $ReconnectDelay) }
else { $flags += @('--engine', $Engine) }
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
Invoke-Compose build api redis
Invoke-Compose @compose build benchmark analysis
try {
    Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_archive_outage @flags
} finally {
    Invoke-Compose @compose run --rm --no-deps analysis python -m benchmarks.analyse_results --results $root
    Write-Host "Results: $root"
}
