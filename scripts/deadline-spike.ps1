param(
    [ValidateRange(1,200)][int[]]$Auctions = @(1,60),
    [ValidateRange(1,1000)][int]$Watchers = 120,
    [ValidateRange(1,200)][int]$BidsPerPhase = 120,
    [ValidateRange(1,100)][int]$Repetitions = 3,
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]*$')][string]$Label = 'deadline-spike'
)
. "$PSScriptRoot/compose.ps1"
if ($Auctions | Where-Object { $_ -gt [Math]::Min($Watchers, $BidsPerPhase) }) {
    throw 'Each auction needs at least one watcher and bidder.'
}
$commit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Could not identify the checkout.' }
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = "results/reports/$Label-$(Get-Date -Format 'yyyyMMdd-HHmmss')-$suffix"
New-Item -ItemType Directory -Path $root | Out-Null
git diff HEAD --binary "--output=$root/source.patch"
if ($LASTEXITCODE -ne 0) { throw 'Could not capture source changes.' }
Copy-Item -LiteralPath 'benchmarks/run_deadline_spike.py','benchmarks/run_fanout.py','scripts/deadline-spike.ps1' -Destination $root
$flags = @('--watchers', $Watchers, '--bids', $BidsPerPhase, '--repetitions', $Repetitions, '--output', "$root/raw", '--auctions') + $Auctions
$compose = @('-f', 'docker-compose.yml', '-f', 'docker-compose.benchmark.yml')
Invoke-Compose build api redis
Invoke-Compose @compose build benchmark analysis
try {
    Invoke-Compose @compose run --rm --no-deps -e "AUCTIONLAB_GIT_COMMIT=$commit" benchmark python -m benchmarks.run_deadline_spike @flags
} finally {
    Invoke-Compose @compose run --rm --no-deps analysis python -m benchmarks.analyse_results --results $root
    Write-Host "Results: $root"
}
