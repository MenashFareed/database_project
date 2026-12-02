param(
    [ValidateRange(1,2000)][int[]]$Rates = @(400,650,850),
    [ValidateRange(12,600)][int]$Seconds = 180,
    [ValidateRange(1,1000)][int]$Auctions = 1000,
    [ValidateRange(1,100)][int]$Workers = 64,
    [ValidateRange(1,86400)][int]$DrainTimeout = 900,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'archive-capacity',
    [switch]$RepeatBoundary
)
. "$PSScriptRoot/compose.ps1"
if ($Workers -gt $Auctions) { throw 'Workers cannot exceed auctions.' }
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the checkout.' }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
New-Item -ItemType Directory -Path $root | Out-Null
git diff HEAD --binary "--output=$root/source.patch"
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
Copy-Item -LiteralPath 'benchmarks/run_archive_capacity.py','benchmarks/run_storage.py','scripts/archive-capacity.ps1' -Destination $root
$flags = @('--seconds', $Seconds, '--auctions', $Auctions, '--workers', $Workers, '--drain-timeout', $DrainTimeout,
    '--output', "$root/raw", '--rates') + $Rates
if ($RepeatBoundary) { $flags += '--repeat-boundary' }
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
Invoke-Compose build api redis
Invoke-Compose @compose build benchmark analysis
try {
    Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_archive_capacity @flags
} finally {
    Invoke-Compose @compose run --rm --no-deps analysis python -m benchmarks.analyse_results --results $root
    Write-Host "Results: $root"
}
